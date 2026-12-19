"""Optional, best-effort MEGA snapshots of per-chat Finance SQLite files.

Never blocks the Telegram webhook, does not acquire global application locks,
and does not delete originals or remote backups. Snapshot uploads run in a
single daemon thread; each SQLite backup uses the SQLite online backup API.
No unrelated legacy Google/forwarding functionality is simulated.
"""
import gzip
import json
import re
import logging
import os
import shutil
import sqlite3
import subprocess
import tempfile
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from contextlib import closing
from critical_sql import pending as pending_critical
from render_memory import capacity_available
from mega_rc import RcloneRC
from mega_cmd import MegaCMD, MegaCMDStartError

LOG = logging.getLogger('finance26.mega')


class MegaUploadError(RuntimeError):
    """Credential-safe category only; never contain command line or rclone stderr."""


def _rclone_failure_category(exc):
    """Translate rclone's untrusted stderr into a small allowlisted label.

    Never log or persist raw stderr: it can contain remote account identifiers,
    paths, and other sensitive data.
    """
    raw = getattr(exc, 'stderr', b'') or b''
    if isinstance(raw, bytes):
        raw = raw.decode('utf-8', errors='replace')
    raw = raw.lower() if isinstance(raw, str) else ''
    for code in ('MEGACMD_LIST_FORMAT_OR_DUPLICATE','MEGACMD_LIST_FORMAT','MEGACMD_DUPLICATE_NODES','MEGACMD_DUPLICATE_UNVERIFIED','MEGACMD_DUPLICATE_CONTENT_CONFLICT'):
        if code.lower() in raw:return code
    if 'megacmd adapter or local file failed' in raw:return 'MEGACMD_ADAPTER_FAILED'
    if 'megacmd operation failed' in raw:return 'MEGACMD_OPERATION_FAILED'
    if any(part in raw for part in ('not found', 'does not exist', 'no such file', 'object missing')):
        return 'REMOTE_NOT_FOUND'
    if any(part in raw for part in ('unknown backend', 'didn\'t find backend', 'couldn\'t find backend', 'unknown remote type')):
        return 'MEGA_BACKEND_MISSING'
    if any(part in raw for part in ('bad password', 'incorrect password', 'invalid password', 'wrong password', 'invalid credentials', 'access denied', 'login failed', 'authentication failed', 'not authorized', 'permission denied')):
        return 'AUTH_OR_PERMISSIONS'
    if any(part in raw for part in ('429', 'too many requests', 'rate limit', 'temporarily blocked', 'quota exceeded', 'storage exceeded', 'over quota')):
        return 'RATE_LIMIT_OR_QUOTA'
    if any(part in raw for part in ('dial tcp', 'connection refused', 'connection reset', 'timeout', 'timed out', 'dns', 'network unreachable', 'no route to host')):
        return 'NETWORK_OR_TIMEOUT'
    if any(part in raw for part in ('try again later', 'temporarily unavailable', 'temporary failure', 'server busy', 'service unavailable', '503 service')):
        return 'REMOTE_TEMPORARY'
    if any(part in raw for part in ('failed to finish upload', 'invalid arguments')):
        return 'MEGA_UPLOAD_REJECTED'
    return 'RCLONE_FAILED'


def _enabled(raw):
    return str(raw).strip().lower() in {'1', 'true', 'yes', 'on'}


def _positive_int(raw, default, minimum, maximum):
    try:
        return min(max(int(raw), minimum), maximum)
    except (ValueError, TypeError):
        return default


class MegaSnapshots:
    """One per-process backup worker; never part of a finance SQL transaction."""

    def __init__(self, data_dir, environ=None):
        self.env = os.environ if environ is None else environ
        self.data_dir = Path(data_dir)
        self.enabled = _enabled(self.env.get('MEGA_ENABLED', '0')) and \
            self.env.get('MINI_BACKUP_MODE', 'mega').strip().lower() in {'mega', ''}
        self.rclone = self.env.get('RCLONE_BIN', 'rclone')
        self.email = self.env.get('MEGA_EMAIL', '').strip()
        self.password = self.env.get('MEGA_PASSWORD', '')
        self.password_obscured = self.env.get('MEGA_PASSWORD_OBSCURED', '')
        # MEGA location is exclusively configured on Render; no hard-coded
        # folder, no silent cross-bot path substitution, no hidden fallback.
        # A separate Render Web Service can configure MEGA_BACKUP_DIR_mini;
        # a per-bot key (also Render) takes priority when supplied.
        configured_keys=('MEGA_BACKUP_DIR_MINI_1', 'MEGA_BACKUP_DIR_mini')
        self.dir_source=next((key for key in configured_keys
                              if str(self.env.get(key,'')).strip()), 'NOT_CONFIGURED')
        requested=(str(self.env.get(self.dir_source,'')).strip()
                   if self.dir_source!='NOT_CONFIGURED' else '')
        segments=[part for part in requested.strip('/').split('/') if part]
        if requested and (not segments or any(part in ('.','..') for part in segments) or
                          any('\\' in part or '\x00' in part or ':' in part for part in segments)):
            raise ValueError('Invalid MEGA backup directory from Render environment')
        self.remote_dir='/'.join(segments) if requested else ''
        self.poll_seconds = _positive_int(self.env.get('MINI_BACKUP_POLL_SECONDS', '60'), 60, 20, 3600)
        self.min_seconds = _positive_int(self.env.get('MINI_BACKUP_MIN_INTERVAL_SECONDS', '480'), 480, 120, 86400)
        self.period_seconds = 12 * 3600  # Full base snapshot twice per day
        self.timeout = _positive_int(self.env.get('MEGA_TIMEOUT', '120'), 120, 30, 900)
        self.dirty = threading.Event()
        self.stop = threading.Event()
        self._worker = None
        self._rclone_env = None
        self._rc = None
        self.transport = str(self.env.get('MEGA_TRANSPORT', 'rcd')).strip().lower()
        if self.transport not in ('rcd','cli','megacmd'):raise ValueError('MEGA_TRANSPORT must be rcd, cli or megacmd')
        self.requested_transport=self.transport
        self.boot_fallback_reason=''
        self.boot_rcd_fallback=_enabled(self.env.get('MEGA_BOOT_RCD_FALLBACK','1'))
        self._require_existing_snapshot=False
        self.last_success = 0.0
        self.last_full_uploaded = 0.0
        self.failure_count = 0
        self.next_retry = 0.0
        self.critical_wake = threading.Event()
        self.critical_worker = None
        self.critical_poll = _positive_int(self.env.get('MINI_CRITICAL_POLL_SECONDS','5'), 5, 1, 60)
        self._critical_running = set()
        self._critical_retry = {}
        self._critical_errors = {}
        self._critical_hints = set()
        self._critical_hint_lock = threading.Lock()
        # Free Render: bounded critical concurrency, fast follow-up after commit.
        self._critical_slots = 3
        # Two lower-priority uploads at most, and only one UI upload.
        # A new finance commit has a reserved slot even under forwarding/UI load.
        self._archive_quiet_seconds=20
        self._last_critical_activity=time.monotonic()
        self._archive_snapshot_stamp=''
        self._critical_priority_cursor = 0
        self.critical_failures = 0
        self.last_critical_ok = 0.0
        self.last_critical_ms = None
        self.last_critical_detail = None
        # No global MEGA network mutex: critical files for different chats
        # may upload concurrently with a full snapshot.
        self._active_stamp = ''
        self._snapshot_checkpoints = {}
        self._module_checkpoints = {}
        self._published_seq = {}
        self._critical_scan_offset = 0
        self._archive_request = threading.Event()
        self._archive_modules = set()
        self._archive_worker = None
        self.urgent_snapshot = threading.Event()
        self._snapshot_reason = 'bootstrap'
        self.snapshot_wake = threading.Event()
        self.browser_files = []
        self.browser_dir = ''
        self.browser_total = 0
        self.browser_at = 0.0
        self.browser_loading = False
        # Bounded per-folder cache: revisiting folders does not log into MEGA again.
        # A manual refresh or successful new snapshot invalidates this cache.
        self.browser_cache = {}
        self.browser_cache_seconds = _positive_int(
            self.env.get('MEGA_BROWSER_CACHE_SECONDS', '900'), 900, 30, 3600)
        self.browser_cache_hits = 0
        self.setup_problem = ''
        self.last_snapshot_error = ''
        self.snapshot_running = False
        self.last_snapshot_files = 0
        self.on_snapshot_result = None
        self.restore_request_lock = threading.RLock()
        self.reconnect_lock = threading.Lock()
        self.reconnect_requested = threading.Event()
        self.reconnect_thread = None

    def pending_restore(self):
        path=self.data_dir/'_mega_restore_pending.json'
        try:
            return json.loads(path.read_text('utf-8'))
        except FileNotFoundError:return None

    def queue_restore_snapshot(self, modules=()):
        """Persist a priority request even when the cloud transport is down."""
        if not self.enabled:return 'disabled'
        with self.restore_request_lock:
            old=self.pending_restore() or {}
            names=sorted(set(old.get('modules',[])) | set(modules))
            self.data_dir.mkdir(parents=True,exist_ok=True)
            path=self.data_dir/'_mega_restore_pending.json'
            tmp=path.with_suffix('.tmp')
            with tmp.open('w',encoding='utf-8') as f:
                json.dump({'id':uuid.uuid4().hex,'modules':names},f);f.flush();os.fsync(f.fileno())
            os.replace(tmp,path)
            fd=os.open(self.data_dir,os.O_RDONLY)
            try:os.fsync(fd)
            finally:os.close(fd)
        self.mark_dirty()
        if self.snapshot_now('manual_restore'):return 'queued'
        self.reconnect_requested.set()
        return 'waiting_connection'

    def finish_restore_snapshot(self, request):
        if not request:return
        with self.restore_request_lock:
            if self.pending_restore()==request:
                (self.data_dir/'_mega_restore_pending.json').unlink(missing_ok=True)
                LOG.info('MEGA manual restore snapshot confirmed')


    def mark_dirty(self,chat_id=None,module='finance'):
        if self.enabled:
            self._last_critical_activity=time.monotonic()
            if type(chat_id) is int and chat_id and module in ('finance','forwarding','ui'):
                # Cheap address hint after a known commit; legacy callers still
                # trigger the full recovery scan and cannot lose their events.
                with self._critical_hint_lock:
                    if len(self._critical_hints)<128:self._critical_hints.add((f'chat_{chat_id}',module))
            self.dirty.set()  # Ordinary changes go via critical SQL outbox, not full snapshots.
            self.critical_wake.set()
            if not self.last_success:
                self.snapshot_wake.set()  # First new finance DB needs a base snapshot. 

    def snapshot_now(self,reason='manual'):
        """Explicit priority snapshot, e.g. after successful manual restore.

        No network access in the caller. A failed upload is retried by the worker.
        """
        if not self.enabled or not self.remote_dir or self._rclone_env is None or not (self._worker and self._worker.is_alive()):return False
        # A manual user request must not silently wait for a previous retry cooldown.
        self.next_retry=0.0
        self._snapshot_reason=str(reason)[:32]
        self.urgent_snapshot.set()
        self.snapshot_wake.set()
        self.critical_wake.set()
        return True

    def _run_rclone(self, cmd, **kwargs):
        if self._rc is not None:
            return self._rc.run(cmd, **kwargs)
        return subprocess.run(cmd, **kwargs)

    def switch_boot_to_rcd(self, reason):
        """Startup-only transport change; never retry uncertain uploads."""
        # Startup timeouts before any backup writer is running are safe to
        # retry via RCD. Do not bypass explicit authentication, MFA, TLS,
        # rate-limit or data-integrity failures. The diagnostic is allowlisted.
        timeout_stage, _, hint = reason.partition(':')
        startup_timeout = (timeout_stage in {
            'MEGACMD_LOGIN_TIMEOUT', 'MEGACMD_SERVER_TIMEOUT',
            'MEGACMD_SESSION_CHECK_TIMEOUT'} and hint in {
            '', 'FETCH_NODES_OBSERVED', 'LOGIN_REQUEST_OBSERVED',
            'LOCAL_SERVER_OR_IPC', 'NO_SPECIFIC_VENDOR_REASON',
            'NETWORK_TIMEOUT_OR_CONNECT_FAILURE'})
        if (not self.enabled or not self.boot_rcd_fallback or self.transport!='megacmd' or
            not (startup_timeout or reason=='MEGA_RESTORE_MEGACMD_LIST_FORMAT') or
            not self.email or not (self.password or self.password_obscured) or
            self._worker is not None or self.critical_worker is not None):return False
        if self._rc is not None:self._rc.close()
        self._rc=None;self._rclone_env=None
        self.transport='rcd';self._require_existing_snapshot=True
        self.boot_fallback_reason=reason
        self.setup_problem=''
        LOG.warning('MEGA boot transport fallback requested=megacmd effective=rcd reason=%s; same remote; strict recovery',reason)
        return True

    def _setup(self):
        if not self.enabled:
            return False
        if self._rclone_env is not None:
            if self._rc is not None:self._rc.ensure_started()
            return True
        if not self.remote_dir:
            self.setup_problem='MEGA_BACKUP_DIR_REQUIRED'
            LOG.error('MEGA_ENABLED=1 but no MEGA backup directory was configured in Render; '
                      'set %s or MEGA_BACKUP_DIR_mini', 'MEGA_BACKUP_DIR_MINI_1')
            return False
        if self.transport == 'megacmd':
            session=str(self.env.get('MEGACMD_SESSION','')).strip()
            if not session and not (self.email and self.password):
                self.setup_problem='MEGACMD_PASSWORD_OR_SESSION_REQUIRED'
                raise RuntimeError(self.setup_problem)
            # Keep one private HOME and daemon for this container, including
            # failed attempts. Explicit boot fallback closes it; retries do not.
            if self._rc is None:self._rc=MegaCMD(self.env,self.email,self.password,session)
            client=self._rc
            try:client.ensure_started()
            except (OSError,subprocess.SubprocessError,RuntimeError) as exc:
                self.setup_problem=str(exc) if isinstance(exc,MegaCMDStartError) else 'MEGACMD_START_FAILED'
                raise RuntimeError(self.setup_problem) from None
            self._rclone_env=client.env;self.setup_problem=''
            LOG.info('MEGA transport=megacmd (no implicit fallback)')
            return True
        if not shutil.which(self.rclone):
            self.setup_problem='RCLONE_BINARY_MISSING'
            LOG.error('MEGA_ENABLED=1, but rclone binary is unavailable; backups disabled')
            return False
        if not self.email or not (self.password or self.password_obscured):
            self.setup_problem='MEGA_EMAIL_OR_PASSWORD_MISSING'
            LOG.error('MEGA_ENABLED=1 but MEGA_EMAIL or MEGA_PASSWORD is missing')
            return False
        # Local capability test before touching credentials or contacting MEGA.
        # Debian bookworm's rclone lacks Mega; fail with an actionable message.
        probe = subprocess.run([self.rclone, 'config', 'providers'],
                               capture_output=True, text=True, timeout=15, check=True)
        try:
            backends = json.loads(probe.stdout)
        except (ValueError, TypeError) as exc:
            raise RuntimeError('RCLONE_PROVIDER_LIST_INVALID') from exc
        if not isinstance(backends, list) or not any(
            isinstance(b, dict) and str(b.get('Name','')).lower() == 'mega' for b in backends
        ):
            self.setup_problem='RCLONE_MEGA_BACKEND_MISSING'
            LOG.error('RCLONE_MEGA_BACKEND_MISSING: install the official rclone binary, not Debian apt rclone')
            return False
        if self.password_obscured:
            obscure = self.password_obscured.strip()
        else:
            # Never pass the password as a CLI argument or log it.
            result = subprocess.run([self.rclone, 'obscure', '-'], input=self.password+'\n',
                                    text=True, capture_output=True, timeout=15, check=True)
            obscure = result.stdout.strip()
            if not obscure:
                self.setup_problem='MEGA_PASSWORD_OBSCURE_FAILED'
                LOG.error('Cannot obscure MEGA password')
                return False
        # These variables exist only in child subprocesses, not app logs or Docker layers.
        # Do not forward unrelated sensitive Render variables (e.g. Google keys)
        # to the child rclone process.
        remote_env = {key: value for key, value in self.env.items() if key in {
            'PATH', 'HOME', 'TMPDIR', 'LANG', 'LC_ALL', 'TZ',
            'SSL_CERT_FILE', 'SSL_CERT_DIR', 'HTTPS_PROXY', 'HTTP_PROXY', 'NO_PROXY',
            'https_proxy', 'http_proxy', 'no_proxy'
        }}
        remote_env['RCLONE_CONFIG_FINANCE24_TYPE'] = 'mega'
        remote_env['RCLONE_CONFIG_FINANCE24_USER'] = self.email
        remote_env['RCLONE_CONFIG_FINANCE24_PASS'] = obscure
        remote_env['RCLONE_CONFIG'] = '/dev/null'
        remote_env['GOMEMLIMIT']=self.env.get('MINI_RCLONE_GOMEMLIMIT','64MiB')
        remote_env['GOMAXPROCS']=str(_positive_int(self.env.get('MINI_RCLONE_GOMAXPROCS','2'),2,1,16))
        if self.transport == 'rcd':
            client = RcloneRC(self.rclone, remote_env)
            try:client.ensure_started()
            except (OSError, subprocess.SubprocessError):
                client.close()
                self.setup_problem='RCD_START_FAILED'
                raise RuntimeError('RCD_START_FAILED') from None
            self._rc = client
        self._rclone_env = remote_env
        LOG.info('MEGA transport=%s (no implicit fallback)',self.transport)
        self.setup_problem = ''
        return True

    def start(self):
        if not self.enabled:
            self.setup_problem='MEGA_DISABLED_CHECK_MEGA_ENABLED'
            return False
        try:
            if self._rclone_env is None and not self._setup():
                return False
        except (OSError, subprocess.SubprocessError, RuntimeError) as exc:
            self.setup_problem=('MEGACMD_INIT_' if self.transport=='megacmd' else 'RCLONE_INIT_')+type(exc).__name__.upper()
            LOG.error('MEGA backup initialization failed (%s): check official rclone installation', type(exc).__name__)
            return False
        # Establish the housekeeping worker before any production snapshot can
        # finish so snapshot completion always delegates archiving.
        self._archive_worker = threading.Thread(target=self._archive_critical_loop, daemon=True, name='mega-lowpriority-archive')
        self._archive_worker.start()
        self._worker = threading.Thread(target=self._loop, daemon=True, name='mega-finance-snapshots')
        self._worker.start()
        self.critical_worker = threading.Thread(target=self._critical_loop, daemon=True,
                                                name='mega-critical-events')
        self.critical_worker.start()
        LOG.info('MEGA critical cumulative journal enabled (event-triggered, idle_check=%ss, path=%s/finance_2_6/critical_v2)',
                 self.critical_poll, self.remote_dir)
        LOG.info('MEGA finance snapshots worker enabled (dir=%s, env=%s, priority_lane=independent, periodic=%ss)',
                 self.remote_dir, self.dir_source, self.period_seconds)
        return True

    def _unchanged_since_full(self):
        if not self.last_full_uploaded or time.time()-self.last_full_uploaded>=24*3600 or self.dirty.is_set():return False
        files=[p for p in self.data_dir.glob('chat_*/*.sqlite3') if p.name in ('finance.sqlite3','forwarding.sqlite3','ui.sqlite3') and re.fullmatch(r'chat_-?\d+',p.parent.name)]
        if not files or {(p.parent.name,p.stem) for p in files}!=set(self._snapshot_checkpoints):return False
        for path in files:
            key=(path.parent.name,path.stem)
            try:
                with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True,timeout=.1)) as db:
                    row=db.execute("SELECT seq FROM sqlite_sequence WHERE name='critical_events'").fetchone()
                    if int(row[0] if row else 0)!=int(self._snapshot_checkpoints[key]):return False
            except (sqlite3.Error,OSError):return False
        return not self.dirty.is_set()

    def _loop(self):
        # Only bootstrap a new snapshot when no complete v2 base was restored.
        if self.pending_restore():
            self.snapshot_now(reason='manual_restore')
        elif not self._active_stamp and any(self.data_dir.glob('chat_*/*.sqlite3')):
            self.snapshot_now(reason='bootstrap')
        while not self.stop.is_set():
            self.snapshot_wake.wait(self.poll_seconds)
            self.snapshot_wake.clear()
            now=time.monotonic()
            urgent=self.urgent_snapshot.is_set()
            periodic=bool(self.last_success and now-self.last_success>=self.period_seconds)
            bootstrap=bool(not self._active_stamp and any(self.data_dir.glob('chat_*/*.sqlite3')))
            if now<self.next_retry or not (urgent or periodic or bootstrap):
                continue
            if periodic and not urgent and not bootstrap and self._unchanged_since_full():
                self.last_success=now
                LOG.info('MEGA periodic snapshot skipped: no business changes since verified base')
                continue
            self.urgent_snapshot.clear()
            self.dirty.clear()  # Preserve new changes made while uploading.
            reason=self._snapshot_reason if urgent else ('periodic' if periodic else 'bootstrap')
            LOG.info('MEGA full snapshot started (reason=%s)',reason)
            self.snapshot_running=True
            try:
                request=self.pending_restore()
                uploaded=self.snapshot()
                if uploaded:
                    self.finish_restore_snapshot(request)
                    self.last_success=time.monotonic()
                    self.last_full_uploaded=time.time()
                    self.failure_count=0
                    self.next_retry=0.0
                    LOG.info('MEGA snapshot uploaded for %d module SQLite databases', uploaded)
                    self.last_snapshot_error=''
                    self.last_snapshot_files=uploaded
                    self.browser_cache.clear()  # A fresh remote snapshot may change listings.
                    self.critical_wake.set()  # Immediately publish post-snapshot deltas.
                    self.snapshot_running=False
                    if callable(self.on_snapshot_result):
                        try:self.on_snapshot_result(uploaded,'')
                        except Exception:LOG.exception('MEGA snapshot UI notification failed')
                else:
                    self.last_snapshot_error='NO_LOCAL_SQLITE_FILES'
                    if request:
                        self.urgent_snapshot.set();self.next_retry=time.monotonic()+60
                    self.snapshot_running=False
                    if callable(self.on_snapshot_result):
                        try:self.on_snapshot_result(0,self.last_snapshot_error)
                        except Exception:LOG.exception('MEGA snapshot UI notification failed')
            except Exception as exc:
                self.dirty.set()
                self.urgent_snapshot.set()
                self.failure_count+=1
                retry_seconds=min(1800,60*(2**min(self.failure_count,5)))
                self.next_retry=time.monotonic()+retry_seconds
                kind=str(exc) if isinstance(exc,MegaUploadError) else type(exc).__name__
                self.last_snapshot_error=kind
                self.snapshot_running=False
                if callable(self.on_snapshot_result):
                    try:self.on_snapshot_result(0,kind)
                    except Exception:LOG.exception('MEGA snapshot UI notification failed')
                LOG.warning('MEGA snapshot failed (%s), retry in %ss',kind,retry_seconds)
            finally:
                self.snapshot_running=False

    def _snapshot_file(self,source,tmp,remote):
        chatname=source.parent.name;module=source.stem
        target=Path(tmp)/f'{chatname}.{module}.sqlite3'
        with closing(sqlite3.connect(f'file:{source.resolve()}?mode=ro',uri=True,timeout=3)) as origin:
            with closing(sqlite3.connect(str(target))) as dest:
                origin.backup(dest,pages=100,sleep=0.01)
        with closing(sqlite3.connect(str(target))) as check:
            if check.execute('PRAGMA quick_check').fetchone()[0]!='ok':
                raise RuntimeError('SQLite snapshot integrity check failed')
            required={'finance':{'ledger','categories','daily_totals','currency_balances'},'forwarding':{'settings','routes','deliveries'},'ui':{'panel','states','currency_panels'}}[module]
            present={r[0] for r in check.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if not required<=present:raise RuntimeError('MODULE_SCHEMA_NOT_READY')
            checkpoint=0
            if module in ('finance','forwarding','ui'):
                if check.execute("SELECT 1 FROM sqlite_master WHERE name='sqlite_sequence'").fetchone():
                    row=check.execute("SELECT COALESCE(MAX(seq),0) FROM sqlite_sequence WHERE name='critical_events'").fetchone()
                    if row:checkpoint=int(row[0])
                if check.execute("SELECT 1 FROM sqlite_master WHERE name='critical_events'").fetchone():
                    checkpoint=max(checkpoint,int(check.execute(
                        'SELECT COALESCE(MAX(id),0) FROM critical_events').fetchone()[0]))
                    check.execute('DELETE FROM critical_events')
                    check.commit()
                    check.execute('VACUUM')
        
        compressed=Path(tmp)/f'{chatname}.{module}.sqlite3.gz'
        with open(target,'rb') as inp,gzip.open(compressed,'wb',compresslevel=3) as out:
            shutil.copyfileobj(inp,out,1024*256)
        target.unlink(missing_ok=True)
        from hashlib import sha256
        hash_value=sha256()
        with open(compressed,'rb') as fp:
            for part in iter(lambda:fp.read(256*1024),b''):hash_value.update(part)
        rel=f'{chatname}/{module}.sqlite3.gz'
        remote_path=f'{remote}/{rel}'
        self._upload([self.rclone,'--ask-password=false','--transfers=1','--checkers=1',
            '--buffer-size=1M','--retries=1','copyto',str(compressed),remote_path])
        item={'path':rel,'size':compressed.stat().st_size,
            'sha256':hash_value.hexdigest(),'checkpoint':checkpoint}
        compressed.unlink(missing_ok=True)
        return item

    def snapshot(self):
        """Complete, recoverable base. Manifest is uploaded LAST (commit marker).

        Each module uses SQLite online backup without a shared finance lock. New
        writes after its checkpoint stay in the critical-event stream.
        """
        files = sorted(p for p in self.data_dir.glob('chat_*/*.sqlite3')
                       if p.name in {'finance.sqlite3','forwarding.sqlite3','ui.sqlite3'})
        if not files:return 0
        if self._rclone_env is None:raise RuntimeError('MEGA backup worker not configured')
        stamp=datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')+'_'+uuid.uuid4().hex[:8]
        uploaded=0;manifest_items=[];checkpoints={}
        with tempfile.TemporaryDirectory(prefix='finance_snapshot_') as tmp:
            for source in files:
                chatname=source.parent.name
                if not re.fullmatch(r'chat_-?\d+',chatname):continue
                module=source.stem
                item=self._snapshot_file(source,tmp,f'finance24:{self.remote_dir}/finance_2_6/{stamp}')
                manifest_items.append(item);checkpoints[(chatname,module)]=item['checkpoint'];uploaded+=1
            # A partial/upload-interrupted folder must NEVER be used for recovery.
            manifest={'kind':'pereprava_snapshot_v2','stamp':stamp,'complete':True,
                      'files':manifest_items,'created_utc':datetime.now(timezone.utc).isoformat()}
            marker=Path(tmp)/'manifest.json'
            marker.write_text(json.dumps(manifest,ensure_ascii=False,separators=(',',':')),encoding='utf-8')
            self._upload([self.rclone,'--ask-password=false','--retries=1',
                'copyto',str(marker),f'finance24:{self.remote_dir}/finance_2_6/{stamp}/manifest.json'])
        # The remote commit marker exists. Prune only events already contained
        # in this base. SQL triggers append newer rows concurrently.
        self._active_stamp=stamp
        self._snapshot_checkpoints=checkpoints
        for (chat,module),checkpoint in checkpoints.items():
            path=self.data_dir/chat/(module+'.sqlite3')
            try:
                with closing(sqlite3.connect(str(path),timeout=0.5,isolation_level=None)) as db:
                    db.execute('DELETE FROM critical_events WHERE id<=?',(checkpoint,))
            except sqlite3.Error:LOG.warning('Critical history prune deferred for %s/%s',chat,module)
        self.critical_wake.set()
        # Production snapshot completion does not wait on remote housekeeping.
        if self._archive_worker is not None and self._archive_worker.is_alive():
            self._archive_snapshot_stamp=stamp
            self._archive_request.set()
        else:
            # Explicit maintenance/tests without background workers.
            self._archive_previous_snapshots(stamp)
        return uploaded

    def base_checkpoint(self,key):
        full=self._snapshot_checkpoints.get(key);single=self._module_checkpoints.get(key)
        if full is None:return single
        if single is None:return full
        return max(full,single)

    def _commit_module_base(self,source):
        """New chat/module gets its own immutable verified base, not a full backup."""
        key=(source.parent.name,source.stem)
        stamp=datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')+'_'+uuid.uuid4().hex[:8]
        remote=f'finance24:{self.remote_dir}/finance_2_6/module_bases_v1/{key[0]}/{key[1]}/{stamp}'
        with tempfile.TemporaryDirectory(prefix='module_base_') as tmp:
            item=self._snapshot_file(source,tmp,remote)
            marker=Path(tmp)/'manifest.json'
            marker.write_text(json.dumps({'kind':'pereprava_snapshot_v2','stamp':stamp,'complete':True,'files':[item]},separators=(',',':')),encoding='utf-8')
            self._upload([self.rclone,'--ask-password=false','--retries=1','copyto',str(marker),remote+'/manifest.json'])
        checkpoint=item['checkpoint']
        # Full snapshot may have completed concurrently. Both bases exist remotely.
        self._module_checkpoints[key]=checkpoint
        try:
            with closing(sqlite3.connect(source,timeout=.5,isolation_level=None)) as db:
                db.execute('DELETE FROM critical_events WHERE id<=?',(checkpoint,))
        except sqlite3.Error as exc:LOG.warning('MEGA module base committed; journal cleanup deferred type=%s',type(exc).__name__)
        LOG.info('MEGA independent module base committed chat=%s module=%s seq=%d',*key,checkpoint)
        return self.base_checkpoint(key)

    def _upload(self,cmd):
        """Independent direct MEGA call; NEVER acquired by webhook/SQL handlers."""
        critical=bool(cmd) and ('/critical/' in str(cmd[-1]) or '/critical_v2/' in str(cmd[-1]))
        started=time.monotonic()
        try:
            self._run_rclone(cmd,env=self._rclone_env,check=True,timeout=self.timeout,
                           stdout=subprocess.DEVNULL,stderr=subprocess.PIPE)
        except subprocess.CalledProcessError as exc:
            raise MegaUploadError(_rclone_failure_category(exc)) from None
        except subprocess.TimeoutExpired:
            raise MegaUploadError('NETWORK_OR_TIMEOUT') from None
        if critical:
            self.last_critical_ms=int((time.monotonic()-started)*1000)
            LOG.info('MEGA critical file acknowledged in %d ms (transport=%s)',self.last_critical_ms,self.transport)

    def _archive_previous_snapshots(self,latest,*,background=False):
        """Move previous complete timestamped snapshots into archive/.

        Failures are best-effort; no existing snapshot is deleted. The latest
        timestamp folder remains at the root of the finance_2_6 namespace.
        """
        root=f'finance24:{self.remote_dir}/finance_2_6'
        try:
            proc=self._run_rclone([self.rclone,'lsf','--dirs-only','--max-depth','1',root],
                env=self._rclone_env,capture_output=True,text=True,timeout=self.timeout,check=True)
            if not isinstance(proc.stdout,str):return
            old=[x.strip('/') for x in proc.stdout.splitlines()
                 if re.fullmatch(r'\d{8}T\d{6}Z_[0-9a-f]{8}/?',x.strip())
                 and x.strip('/')[:16]<latest[:16]]
            # Limit work per scheduled pass; older folders are reconciled later.
            for stamp in sorted(old)[:1 if background else 8]:
                if background and not self._archive_idle():return False
                try:
                    self._upload([self.rclone,'--ask-password=false','--transfers=1',
                        '--checkers=1','moveto',f'{root}/{stamp}',f'{root}/archive/{stamp}'])
                except (MegaUploadError,OSError) as exc:
                    LOG.warning('MEGA archive move deferred (%s)',type(exc).__name__)
                    return False
            return len(old)<=1 if background else True
        except (OSError,subprocess.SubprocessError):
            LOG.warning('MEGA archive listing temporarily unavailable; snapshots preserved')
            return False

    def list_remote_files(self, limit=300, force=False):
        """List just the current folder. Cache repeat visits; no global tree walk.

        MEGA's rclone backend authenticates and fetches directory metadata in a
        fresh process per call. This is slow even for one 3-KB file. Reuse bounded
        results for back/up navigation; explicit refresh bypasses the cache.
        """
        if not self.enabled or not self.remote_dir or self._rclone_env is None:
            raise MegaUploadError('MEGA_NOT_CONNECTED')
        directory = self.browser_dir
        now = time.monotonic()
        entry = self.browser_cache.get(directory)
        if not force and entry and now - entry[0] <= self.browser_cache_seconds:
            self.browser_files = [dict(item) for item in entry[1]][:limit]
            self.browser_total = entry[2]
            self.browser_at = time.time()
            self.browser_cache_hits += 1
            LOG.info('MEGA folder listing cache hit (depth=%d, items=%d)',
                     directory.count('/') + bool(directory), self.browser_total)
            return self.browser_files
        base = f'finance24:{self.remote_dir}'
        location = base + ('/' + directory if directory else '')
        started = time.monotonic()
        try:
            proc = self._run_rclone([self.rclone, '--ask-password=false',
                    '--retries=1', '--low-level-retries=1', 'lsjson',
                    '--max-depth', '1', location],
                    env=self._rclone_env, capture_output=True, text=True,
                    timeout=self.timeout, check=True)
            if not isinstance(proc.stdout, str) or len(proc.stdout) > 8_000_000:
                raise ValueError('MEGA_LIST_TOO_LARGE')
            entries = json.loads(proc.stdout)
            if not isinstance(entries, list):
                raise ValueError('MEGA_LIST_RESPONSE_INVALID')
        except subprocess.CalledProcessError as exc:
            raise MegaUploadError('MEGA_LIST_' + _rclone_failure_category(exc)) from None
        except subprocess.TimeoutExpired:
            raise MegaUploadError('MEGA_LIST_TIMEOUT') from None
        except (OSError, ValueError, TypeError):
            raise MegaUploadError('MEGA_LIST_FAILED') from None
        files = []
        for item in entries:
            if not isinstance(item, dict):
                continue
            name = str(item.get('Path') or '')
            if not name or name.startswith('/') or name in ('.', '..') or '/' in name or '\\' in name:
                continue
            is_dir = bool(item.get('IsDir'))
            if not is_dir and not name.lower().endswith((
                    '.sqlite3.gz','.sqlite.gz','.db.gz','.json.gz','.csv.gz',
                    '.zip','.sqlite3','.db')):
                continue
            path = directory + '/' + name if directory else name
            files.append({'path': path, 'name': name,
                          'size': max(0, int(item.get('Size') or 0)),
                          'time': str(item.get('ModTime') or ''),
                          'is_dir': is_dir})
        folders = sorted((item for item in files if item['is_dir']),
                         key=lambda x: x['name'].casefold())
        ordinary = sorted((item for item in files if not item['is_dir']),
                          key=lambda x: (x['time'], x['name']), reverse=True)
        files = folders + ordinary
        # Limit in-memory cache and list size, avoiding whole-drive inventory.
        self.browser_total = len(files)
        self.browser_files = files[:limit]
        self.browser_at = time.time()
        for key,entry in list(self.browser_cache.items()):
            if now-entry[0]>self.browser_cache_seconds:self.browser_cache.pop(key,None)
        if len(self.browser_cache) >= 8:
            oldest = min(self.browser_cache, key=lambda key: self.browser_cache[key][0])
            self.browser_cache.pop(oldest, None)
        self.browser_cache[directory] = (time.monotonic(),
                                         [dict(item) for item in self.browser_files],
                                         self.browser_total)
        LOG.info('MEGA folder listed (depth=%d, items=%d, elapsed_ms=%d)',
                 directory.count('/') + bool(directory), len(self.browser_files),
                 round((time.monotonic() - started)*1000))
        return self.browser_files

    def enter_browser_folder(self, item):
        if item not in self.browser_files or not item.get('is_dir'):
            raise MegaUploadError('MEGA_FOLDER_INVALID')
        self.browser_dir = item['path']
        self.browser_files = []
        self.browser_at = 0

    def up_browser_folder(self):
        self.browser_dir = self.browser_dir.rpartition('/')[0]
        self.browser_files = []
        self.browser_at = 0

    def select_browser_file(self, index):
        """Capture a validated immutable selection *before* starting a worker.

        A concurrent listing refresh must not invalidate an already clicked file.
        """
        if index < 0 or index >= len(self.browser_files):
            raise MegaUploadError('MEGA_FILE_SELECTION_INVALID')
        item = dict(self.browser_files[index])
        if item.get('is_dir') or time.time() - self.browser_at > 900:
            raise MegaUploadError('MEGA_FILE_SELECTION_EXPIRED')
        self._check_download_item(item)
        return item

    @staticmethod
    def _check_download_item(item):
        path = item.get('path', '')
        if not isinstance(path, str) or not path or path.startswith('/') or '\\' in path or \
                any(part in ('', '.', '..') for part in path.split('/')) or ':' in path or '\x00' in path:
            raise MegaUploadError('MEGA_FILE_PATH_INVALID')
        if item.get('is_dir') or not path.lower().endswith((
                '.sqlite3.gz', '.sqlite.gz', '.db.gz', '.json.gz', '.csv.gz',
                '.zip', '.sqlite3', '.db')):
            raise MegaUploadError('MEGA_FILE_TYPE_INVALID')

    def download_remote_file(self, item, destination, max_size=40*1024*1024):
        """Fetch one confirmed remote file without waiting for snapshot uploads.

        `rclone cat` writes directly to disk; `copyto` is a fallback for rclone
        backend variations. No remote lock is shared with snapshot or journal.
        """
        if not self.enabled or not self.remote_dir or self._rclone_env is None:
            raise MegaUploadError('MEGA_NOT_CONNECTED')
        self._check_download_item(item)
        if int(item.get('size', 0)) > max_size:
            raise MegaUploadError('MEGA_FILE_TOO_LARGE')
        remote = f"finance24:{self.remote_dir}/{item['path']}"
        destination = Path(destination)
        errors = []
        started = time.monotonic()
        for method in (('copyto',) if self._rc is not None else ('cat', 'copyto')):
            try:
                if method == 'cat':
                    with destination.open('wb') as output:
                        self._run_rclone([self.rclone, '--ask-password=false',
                                '--retries=1', '--low-level-retries=1',
                                'cat', remote], env=self._rclone_env, stdout=output,
                                stderr=subprocess.PIPE, timeout=self.timeout, check=True)
                else:
                    self._run_rclone([self.rclone, '--ask-password=false',
                            '--retries=1', '--low-level-retries=1',
                            '--max-size', str(max_size), 'copyto', remote, str(destination)],
                            env=self._rclone_env, stdout=subprocess.DEVNULL,
                            stderr=subprocess.PIPE, timeout=self.timeout, check=True)
                if not destination.exists() or not 0 < destination.stat().st_size <= max_size:
                    raise MegaUploadError('MEGA_DOWNLOADED_SIZE_INVALID')
                expected = int(item.get('size') or 0)
                if expected and destination.stat().st_size != expected:
                    raise MegaUploadError('MEGA_DOWNLOADED_SIZE_MISMATCH')
                LOG.info('MEGA file downloaded (method=%s, bytes=%d, elapsed_ms=%d)',
                         method, destination.stat().st_size,
                         round((time.monotonic() - started) * 1000))
                return destination
            except subprocess.CalledProcessError as exc:
                errors.append(_rclone_failure_category(exc))
                # Retrying through another command cannot fix a missing file,
                # authentication failure, or MEGA quota block; avoid extra logins.
                if errors[-1] in ('REMOTE_NOT_FOUND','AUTH_OR_PERMISSIONS',
                                  'RATE_LIMIT_OR_QUOTA','MEGA_BACKEND_MISSING'):
                    destination.unlink(missing_ok=True)
                    break
            except subprocess.TimeoutExpired:
                errors.append('NETWORK_OR_TIMEOUT')
            except OSError:
                errors.append('LOCAL_IO_ERROR')
            except MegaUploadError as exc:
                errors.append(str(exc))
            destination.unlink(missing_ok=True)
        # Categories are safe: no token, MEGA email, rclone stderr or object path.
        category = next((error for error in errors if error != 'RCLONE_FAILED'),
                        errors[0] if errors else 'UNKNOWN')
        LOG.warning('MEGA download failed (cat=%s, copyto=%s, elapsed_ms=%d)',
                    errors[0] if errors else '-', errors[1] if len(errors)>1 else '-',
                    round((time.monotonic() - started) * 1000))
        raise MegaUploadError('MEGA_DOWNLOAD_' + category)

    def read_remote_file(self, item, max_size=40*1024*1024):
        """Backwards-compatible small-file convenience wrapper."""
        with tempfile.TemporaryDirectory(prefix='finance_mega_dl_') as tmp:
            path = Path(tmp) / 'download.gz'
            self.download_remote_file(item, path, max_size=max_size)
            return path.read_bytes()

    def _critical_wait_seconds(self, now=None):
        """Wake at the next future retry, even with a long configured idle poll.
        An already-due task blocked by memory/slots waits for release or idle poll,
        rather than busy-spinning.
        """
        now=time.monotonic() if now is None else now
        # A due item may have become due between the previous scan and wait,
        # or be blocked by slots/capacity. Recheck it within one second, never
        # spin with a zero timeout.
        deadlines=[max(0.05,deadline-now) if deadline>now else 1.0
                   for _,deadline in self._critical_retry.copy().values()]
        return min([float(self.critical_poll)]+deadlines)

    @staticmethod
    def _critical_error(exc):
        # MegaUploadError is constructed from the allowlisted transport category.
        # Still enforce a safe token; never log credentials, paths or raw stderr.
        if isinstance(exc,MegaUploadError):
            category=str(exc)
            if category in {'MEGACMD_LIST_FORMAT_OR_DUPLICATE','MEGACMD_LIST_FORMAT',
                            'MEGACMD_DUPLICATE_NODES','MEGACMD_DUPLICATE_UNVERIFIED',
                            'MEGACMD_DUPLICATE_CONTENT_CONFLICT','MEGACMD_ADAPTER_FAILED',
                            'MEGACMD_OPERATION_FAILED','REMOTE_NOT_FOUND','MEGA_BACKEND_MISSING',
                            'AUTH_OR_PERMISSIONS','RATE_LIMIT_OR_QUOTA','NETWORK_OR_TIMEOUT',
                            'REMOTE_TEMPORARY','MEGA_UPLOAD_REJECTED','RCLONE_FAILED'}:return category
            return 'MEGA_UPLOAD_ERROR'
        if isinstance(exc,sqlite3.Error):return 'SQLITE_ERROR'
        if isinstance(exc,OSError):return 'LOCAL_IO_ERROR'
        return 'CRITICAL_WORKER_ERROR'

    @staticmethod
    def _critical_retry_seconds(count,category):
        # Never hammer MEGA during rate limiting, quota or authorization errors.
        if category in ('RATE_LIMIT_OR_QUOTA','AUTH_OR_PERMISSIONS','MEGA_BACKEND_MISSING'):
            return min(300,30*2**min(count-1,4))
        return min(60,2**min(max(0,count-1),6))

    def _critical_loop(self):
        """Independent fast lane. Outbox rows remain pending until remote success."""
        while not self.stop.is_set():
            self.critical_wake.wait(self._critical_wait_seconds())
            self.critical_wake.clear()
            try:self.flush_critical_once(background=True)
            except Exception as exc:LOG.warning('MEGA critical scan failed category=%s',self._critical_error(exc))

    def flush_critical_once(self,max_batches=None,*,background=False):
        """Direct per-module workers; no executor, FIFO or shared network lane.

        The scheduler is the sole producer of worker starts. Each module has a
        running marker and independent retry deadline; SQL retains unconfirmed rows.
        The synchronous form remains for maintenance and deterministic recovery tests.
        """
        if not self.enabled or not self.remote_dir or self._rclone_env is None:return 0
        if not self._active_stamp:
            if not self.snapshot_running and not self.urgent_snapshot.is_set():self.snapshot_now(reason='bootstrap')
            return 0
        sources=[p for p in sorted(self.data_dir.glob('chat_*/*.sqlite3'))
                 if p.name in ('finance.sqlite3','forwarding.sqlite3','ui.sqlite3') and
                 re.fullmatch(r'chat_-?\d+',p.parent.name)]
        if not sources:return 0
        if background:
            # A restored/replaced/deleted module must not leave an orphan
            # retry deadline which forces repeated idle scans forever.
            available=set(sources)
            for stale in set(self._critical_retry.copy())-available:
                if stale not in self._critical_running:
                    self._critical_retry.pop(stale,None);self._critical_errors.pop(stale,None)
        offset=self._critical_scan_offset%len(sources)
        selected=(sources[offset:]+sources[:offset])
        self._critical_scan_offset=(offset+1)%len(sources)
        if background:
            # Financial modules first, except a periodic fair pass that gives
            # forwarding/UI a turn even under sustained financial traffic.
            priority={'finance':0,'forwarding':1,'ui':2}
            self._critical_priority_cursor=(self._critical_priority_cursor+1)%4
            if self._critical_priority_cursor==0:
                priority={'ui':0,'forwarding':1,'finance':2}
            with self._critical_hint_lock:
                self._critical_hints.intersection_update((p.parent.name,p.stem) for p in sources)
                hints=set(self._critical_hints)
            selected.sort(key=lambda p:(priority[p.stem],(p.parent.name,p.stem) not in hints))
        selected=selected[:max_batches]
        total=0;error=None
        for source in selected:
            if source in self._critical_running:continue
            if not background:
                try:total+=self._flush_critical_one(source)
                except Exception as exc:
                    if error is None:error=exc
                continue
            failures,deadline=self._critical_retry.get(source,(0,0))
            if time.monotonic()<deadline:continue
            if len(self._critical_running)>=self._critical_slots or not capacity_available():break
            current=tuple(self._critical_running)
            if source.stem!='finance' and sum(p.stem!='finance' for p in current)>=self._critical_slots-1:continue
            if source.stem=='ui' and any(p.stem=='ui' for p in current):continue
            # Check the indexed cursor before launching even an idle worker.
            key=(source.parent.name,source.stem);base=self.base_checkpoint(key)
            if base is not None:
                try:
                    with closing(sqlite3.connect(str(source),timeout=.1)) as db:
                        latest=db.execute('SELECT COALESCE(MAX(id),0) FROM critical_events').fetchone()[0]
                    if latest<=max(base,self._published_seq.get(key,base)):
                        # A full snapshot may already have covered a failed
                        # batch; no remaining upload and no stale error.
                        self._critical_retry.pop(source,None);self._critical_errors.pop(source,None)
                        # Remove only a hint observed by this scan. A later commit
                        # also sets critical_wake, and indexed fallback remains.
                        with self._critical_hint_lock:self._critical_hints.discard(key)
                        continue
                except sqlite3.Error:continue
            self._critical_running.add(source)
            with self._critical_hint_lock:self._critical_hints.discard(key)
            def work(source=source,failures=failures):
                followup=False;key=(source.parent.name,source.stem)
                before_base=self.base_checkpoint(key)
                try:
                    sent=self._flush_critical_one(source)
                    followup=(self.base_checkpoint(key)!=before_base)
                    self._critical_retry.pop(source,None)
                    self._critical_errors.pop(source,None)
                    if sent:
                        self.last_critical_ok=time.time()
                        LOG.info('MEGA critical journal uploaded %d business changes chat=%s module=%s',sent,source.parent.name,source.stem)
                        followup=True
                except Exception as exc:
                    count=failures+1;category=self._critical_error(exc)
                    delay=self._critical_retry_seconds(count,category)
                    self._critical_retry[source]=(count,time.monotonic()+delay)
                    self._critical_errors[source]=category
                    LOG.warning('MEGA critical module deferred chat=%s module=%s category=%s attempt=%d retry_in_s=%s',source.parent.name,source.stem,category,count,delay)
                    followup=True
                finally:
                    self._critical_running.discard(source)
                    # Recheck immediately after releasing the slot: changes may
                    # have arrived while this module was uploading. Failure also
                    # wakes the scheduler to recalculate the exact retry deadline.
                    if followup:self.critical_wake.set()
            try:threading.Thread(target=work,daemon=True,name='mega-critical-'+source.parent.name+'-'+source.stem).start()
            except RuntimeError:
                self._critical_running.discard(source)
                LOG.warning('MEGA critical worker could not start; rows retained')
        self.critical_failures=sum(v[0] for v in self._critical_retry.copy().values())
        if error:raise error
        return total

    def _flush_critical_one(self,source):
        started=time.monotonic();started_wall=time.time()
        chatname=source.parent.name
        key=(chatname,source.stem)
        checkpoint=self.base_checkpoint(key)
        if checkpoint is None:
            checkpoint=self._commit_module_base(source)
        with closing(sqlite3.connect(str(source),timeout=0.5)) as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name='critical_events'").fetchone():return 0
            latest=db.execute('SELECT COALESCE(MAX(id),0) FROM critical_events').fetchone()[0]
            if latest<=max(checkpoint,self._published_seq.get(key,checkpoint)):return 0
            raw=db.execute('SELECT id,table_name,action,key_json,row_json,recorded_at FROM critical_events '
                           'WHERE id>? ORDER BY id LIMIT 50001',(checkpoint,)).fetchall()
        if not raw:return 0
        if len(raw)>50000:
            self.snapshot_now(reason='critical_overflow')
            LOG.warning('Critical tail over 50000 events for %s; full snapshot requested',chatname)
            return 0
        end_seq=int(raw[-1][0])
        if self._published_seq.get(key,checkpoint)>=end_seq:return 0
        if checkpoint!=self.base_checkpoint(key):return 0
        previous=max(checkpoint,int(self._published_seq.get(key,checkpoint)))
        # New trigger timestamps have millisecond resolution. Old/restored rows
        # can still have second resolution. This measures SQL event age, not
        # Telegram ingress or exact COMMIT time.
        oldest=next((x[5] for x in raw if int(x[0])>previous),None)
        oldest_ts=None
        if oldest:
            try:oldest_ts=datetime.fromisoformat(oldest).replace(tzinfo=timezone.utc).timestamp()
            except (TypeError,ValueError,OverflowError):pass
        queue_age_ms=max(0,int((started_wall-oldest_ts)*1000)) if oldest_ts is not None else None
        events=[];expect=checkpoint+1
        for seq,table,action,key_json,row_json,_recorded_at in raw:
            if int(seq)!=expect:
                LOG.error('Critical SQL gap at %s/%s: %d != %d',chatname,source.stem,seq,expect)
                self.snapshot_now(reason='critical_gap');return 0
            events.append({'seq':int(seq),'table':table,'action':action,
                           'key':json.loads(key_json),'row':json.loads(row_json)})
            expect+=1
        envelope={'kind':'pereprava_critical_cumulative_v2',
                  'chat_id':int(chatname[5:]),'module':source.stem,
                  'snapshot':self._active_stamp,'base_seq':checkpoint,
                  'through_seq':end_seq,'events':events}
        with tempfile.TemporaryDirectory(prefix='critical_cumulative_') as tmp:
            stamp=datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
            filename=f'{stamp}_seq{end_seq:012d}_{uuid.uuid4().hex[:8]}.json.gz'
            path=Path(tmp)/filename
            compress_start=time.monotonic()
            with gzip.open(path,'wt',encoding='utf-8',compresslevel=1) as out:
                json.dump(envelope,out,ensure_ascii=False,separators=(',',':'))
            compressed_bytes=path.stat().st_size
            compress_ms=int((time.monotonic()-compress_start)*1000)
            remote=(f'finance24:{self.remote_dir}/finance_2_6/critical_v2/'
                    f'{chatname}/{source.stem}/active/{filename}')
            upload_start=time.monotonic()
            self._upload([self.rclone,'--ask-password=false','--transfers=1',
                          '--checkers=1','--retries=1','copyto',str(path),remote])
            upload_ms=int((time.monotonic()-upload_start)*1000)
        new_events=max(0,end_seq-max(checkpoint,int(self._published_seq.get(key,checkpoint))))
        self._published_seq[key]=end_seq
        self._last_critical_activity=time.monotonic()
        detail={'chat':chatname,'module':source.stem,'through_seq':end_seq,'changes':new_events,
                'bytes':compressed_bytes,'prepare_ms':int((upload_start-started)*1000),
                'compress_ms':compress_ms,'upload_ms':upload_ms,
                'worker_total_ms':int((time.monotonic()-started)*1000),
                'queue_age_ms_est':queue_age_ms,'age_precision_ms':1 if oldest and '.' in oldest else 1000,
                'oldest_age_ms_est':max(0,int((time.time()-oldest_ts)*1000)) if oldest_ts is not None else None}
        self.last_critical_detail=detail
        # Existing owner-only diagnostic menu (NORMAL / SMART / FULL)
        # collects bounded rolling statistics, never per-event contents.
        from mini_diag import sample
        sample('mega_critical_upload',detail['upload_ms'])
        sample('mega_critical_prepare',detail['prepare_ms'])
        if detail['oldest_age_ms_est'] is not None:
            sample('mega_critical_age_est',detail['oldest_age_ms_est'])
            sample('mega_critical_'+source.stem+'_age_est',detail['oldest_age_ms_est'])
        if queue_age_ms is not None:sample('mega_critical_queue_est',queue_age_ms)
        LOG.info('MEGA critical confirmed chat=%s module=%s through_seq=%d changes=%d bytes=%d prepare_ms=%d compress_ms=%d upload_ms=%d worker_total_ms=%d queue_age_ms_est=%s oldest_age_ms_est=%s age_precision_ms=%s',
                 *[detail[k] for k in ('chat','module','through_seq','changes','bytes','prepare_ms','compress_ms','upload_ms','worker_total_ms','queue_age_ms_est','oldest_age_ms_est','age_precision_ms')])
        self._archive_modules.add(key)
        if len(raw)>=1000 and not self.snapshot_running and not self.urgent_snapshot.is_set():
            self.snapshot_now(reason='critical_compaction')
        self._archive_request.set()
        # Cumulative JSON contains all events since the base, but count only
        # newly acknowledged changes in the log/status, not the whole tail.
        return new_events

    def _archive_idle(self):
        return (not self._critical_running and not self._critical_retry and
                not self.snapshot_running and not self.critical_wake.is_set() and
                time.monotonic()-self._last_critical_activity>=self._archive_quiet_seconds)

    def _archive_critical_loop(self):
        """Move old files only after a quiet period; one move per pass."""
        while not self.stop.is_set():
            self._archive_request.wait(10)
            self._archive_request.clear()
            if self.stop.is_set():break
            if not self._archive_idle():continue
            stamp=self._archive_snapshot_stamp
            if stamp:
                if self._archive_previous_snapshots(stamp,background=True) and self._archive_snapshot_stamp==stamp:
                    self._archive_snapshot_stamp=''
                # A single in-flight remote move cannot be preempted. Recheck
                # on next pass, without spinning/crowding the critical stream.
                continue
            for chat,module in tuple(self._archive_modules):
                if not self._archive_idle():break
                active=f'finance24:{self.remote_dir}/finance_2_6/critical_v2/{chat}/{module}/active'
                try:
                    listing=self._run_rclone([self.rclone,'lsf','--files-only',active],
                        env=self._rclone_env,capture_output=True,text=True,timeout=self.timeout,check=True)
                    entries=[x.strip() for x in listing.stdout.splitlines() if re.fullmatch(
                        r'\d{8}T\d{6}Z_seq\d{12}_[0-9a-f]{8}\.json\.gz',x.strip())]
                    if len(entries)<2:
                        self._archive_modules.discard((chat,module));continue
                    latest=max(entries,key=lambda n:(int(re.search(r'_seq(\d{12})_',n).group(1)),n))
                    if not self._archive_idle():break
                    old=next(n for n in entries if n!=latest)
                    archive=active.removesuffix('/active')+'/archive/'+old
                    self._run_rclone([self.rclone,'--ask-password=false','--retries=1',
                                    'moveto',active+'/'+old,archive],env=self._rclone_env,
                                   stdout=subprocess.DEVNULL,stderr=subprocess.PIPE,
                                   timeout=self.timeout,check=True)
                    break
                except (OSError,subprocess.SubprocessError) as exc:
                    LOG.warning('Critical archive housekeeping deferred for %s/%s (%s)',
                                chat,module,type(exc).__name__)
                    break

    def critical_status(self):
        """Status on request only; never counts rows on a normal Telegram event."""
        pending=0;module_pending={k:0 for k in ('finance','forwarding','ui')}
        for path in self.data_dir.glob('chat_*/*.sqlite3'):
            if path.name not in ('finance.sqlite3','forwarding.sqlite3','ui.sqlite3'):
                continue
            try:
                with sqlite3.connect(str(path),timeout=1) as db:
                    if db.execute("SELECT 1 FROM sqlite_master WHERE name='critical_events'").fetchone():
                        count=db.execute('SELECT COUNT(*) FROM critical_events WHERE id>?',
                            (max(self.base_checkpoint((path.parent.name,path.stem)) or 0,
                                 self._published_seq.get((path.parent.name,path.stem),0)),)).fetchone()[0]
                        pending+=count;module_pending[path.stem]+=count
            except sqlite3.Error:
                pass
        return {'enabled': self.enabled, 'active': bool(self._worker and self._worker.is_alive()), 'pending': pending, 'module_pending':module_pending,
                'last_uploaded': int(self.last_critical_ok), 'failures': sum(v[0] for v in self._critical_retry.copy().values()),
                'full_last': int(self.last_full_uploaded),
                'last_error': self.last_snapshot_error,
                'setup_problem': self.setup_problem or ('' if self.enabled else 'MEGA_ENABLED=0'),
                'snapshot_running':self.snapshot_running,
                'restore_snapshot_pending':bool(self.pending_restore()),
                'remote_dir':self.remote_dir, 'last_snapshot_files':self.last_snapshot_files,
                'transport':self.transport, 'last_critical_ms':self.last_critical_ms, 'last_critical_detail':self.last_critical_detail, 'critical_retry_pending':len(self._critical_retry), 'critical_errors':sorted(set(self._critical_errors.copy().values())), 'rcd':self._rc.status() if self._rc and self.transport=='rcd' else None, 'megacmd':self._rc.status() if self._rc and self.transport=='megacmd' else None}
