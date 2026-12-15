"""Mini App cloud isolation and bounded, staged cold restore.
The ordinary bot folder is read-only; unknown cloud status never authorizes writes.
"""
import os
import logging
import time
import queue
import re
import sqlite3
import tempfile
import threading
from contextlib import closing
from pathlib import Path
from mega_backup import MegaSnapshots
from mega_restore_v275 import restore_from_mega, ColdRestoreError, _checkpoint

LOG=logging.getLogger(__name__)

OWN_DIR = 'Pereprava_Mini_App'
MAIN_KEYS = ('MEGA_BACKUP_DIR_MAIN', 'MEGA_BACKUP_DIR_MINI_1', 'MEGA_BACKUP_DIR_mini')
MODULES = {'finance.sqlite3', 'forwarding.sqlite3', 'ui.sqlite3'}

def main_folder(env):
    for key in MAIN_KEYS:
        raw = str(env.get(key, '')).strip().strip('/')
        if not raw:
            continue
        parts = raw.split('/')
        if any(not p or p in ('.', '..') or any(c in p for c in ('\\', ':', '\x00')) for p in parts):
            raise ValueError('MINI_SOURCE_FOLDER_INVALID')
        # Disallow equality or either folder being nested in the other.
        if raw.casefold()==OWN_DIR.casefold() or raw.casefold().startswith(OWN_DIR.casefold()+'/') or OWN_DIR.casefold().startswith(raw.casefold()+'/'):
            raise ValueError('MINI_SOURCE_FOLDER_OVERLAP')
        return raw
    return ''

def local_files(root):
    return [p for p in Path(root).glob('chat_*/*.sqlite3') if p.name in MODULES and re.fullmatch(r'chat_-?\d+',p.parent.name)]

def new_mega(root, environ=None):
    env = dict(os.environ if environ is None else environ)
    # Keep source config independent from the overridden upload destination.
    original = dict(env)
    env['MEGA_BACKUP_DIR_MINI_1'] = OWN_DIR
    env['MEGA_BACKUP_DIR_mini'] = OWN_DIR
    obj = MegaSnapshots(root, env)
    obj.dir_source = 'MINI_APP_CODE'
    obj.mini_source_env = {k: original.get(k, '') for k in MAIN_KEYS}
    return obj

def _copy_local(source, stage):
    for p in local_files(source):
        target=stage/p.relative_to(source)
        target.parent.mkdir(parents=True,exist_ok=True)
        with closing(sqlite3.connect(p.resolve().as_uri()+'?mode=ro',uri=True,timeout=2)) as src, closing(sqlite3.connect(target)) as dst:
            src.backup(dst)

def _clear_inherited_google(stage):
    # Private links belonging to other accounts must not silently receive Mini data.
    for p in stage.glob('chat_*/forwarding.sqlite3'):
        with closing(sqlite3.connect(p)) as db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='settings'").fetchone():
                db.execute("DELETE FROM settings WHERE key='google_spreadsheet_id'")
                db.commit()

def _stage_recovery(worker, source, stage, existing):
    _copy_local(source, stage)
    if not worker._setup():
        raise RuntimeError(worker.setup_problem or 'MEGA_SETUP_FAILED')
    result=restore_from_mega(worker)
    seeded=False
    # A successful empty listing is not a network error. Do not seed over surviving local data.
    if result.get('fresh') and not existing:
        parent=main_folder(worker.mini_source_env)
        if parent:
            worker.remote_dir=parent
            try:
                inherited=restore_from_mega(worker)
                seeded=bool(inherited.get('count'))
            finally:
                worker.remote_dir=OWN_DIR
            if seeded:
                _clear_inherited_google(stage)
            # Source checkpoints and archive metadata never control the Mini folder.
            worker._active_stamp='';worker._snapshot_checkpoints={};worker._module_checkpoints={}
            worker._published_seq.clear();worker.last_success=0;worker.last_full_uploaded=0
    # Create our namespace even if there is no financial data yet.
    # Remote folder creation is deferred until after local recovery succeeds;
    # snapshots also create their destination folders on first upload.
    return {'seeded':seeded,'restored':result.get('count',0),'fresh':result.get('fresh',False)}

def recover(mega, timeout=None):
    """Return by deadline. Late work can only touch its temporary directory.
    On failure do not start uploads against an unverified remote history.
    """
    if not mega.enabled:
        return {'state':'local_only','reason':'MEGA_DISABLED'}
    root=mega.data_dir.resolve();root.parent.mkdir(parents=True,exist_ok=True)
    if timeout is None:
        try:timeout=max(120,min(300,int(os.environ.get('MINI_APP_BOOT_TIMEOUT','120'))))
        except ValueError:timeout=120
    results=queue.Queue(maxsize=1)
    decision=threading.Event();accepted=threading.Event()
    existing=bool(local_files(root))
    request=mega.pending_restore()
    def work():
        with tempfile.TemporaryDirectory(prefix='mini_app_seed_',dir=root.parent) as tmp:
            stage=Path(tmp)/'stage';stage.mkdir()
            worker=new_mega(stage, mega.env)
            worker.mini_source_env=dict(getattr(mega,'mini_source_env',{}))
            try:
                if request:
                    if not worker._setup():raise RuntimeError(worker.setup_problem or 'MEGA_SETUP_FAILED')
                    remote=restore_from_mega(worker)
                    result={'seeded':False,'restored':0,'fresh':remote.get('fresh',False)}
                else:result=_stage_recovery(worker,root,stage,existing)
                results.put((result,worker,stage))
                decision.wait()
                if accepted.is_set():return
            except Exception as e:
                results.put(({'state':'degraded','reason':failure_reason(worker,e)},None,None))
            finally:
                if not accepted.is_set() and worker._rc is not None:
                    try:worker._rc.close()
                    except Exception:pass
    threading.Thread(target=work,daemon=True,name='mini-app-staged-recovery').start()
    try:
        try:result,worker,stage=results.get(timeout=timeout)
        except queue.Empty:return {'state':'degraded','reason':'MEGA_BOOT_TIMEOUT'}
        if worker is None:return result
        root.mkdir(parents=True,exist_ok=True)
        if request:
            _verify_manual_base(mega,worker,stage,request)
            worker._active_stamp='';worker._snapshot_checkpoints={};worker._module_checkpoints={};worker._published_seq.clear()
            worker.last_success=0;worker.last_full_uploaded=0
        # No normal requests have been admitted yet; never overwrite local modules.
        pending=[] if request else [(p,root/p.relative_to(stage)) for p in local_files(stage) if not (root/p.relative_to(stage)).exists()]
        for _,target in pending:
            if any(Path(str(target)+suffix).exists() for suffix in ('-wal','-shm','-journal')):
                raise RuntimeError('MINI_ORPHAN_SQLITE_SIDECAR')
        for p,target in pending:
            target.parent.mkdir(parents=True,exist_ok=True)
            os.link(p,target)
        # Keep the original object identity used by handlers and callbacks.
        callback=mega.on_snapshot_result
        worker.data_dir=root
        mega.__dict__.update(worker.__dict__)
        mega.on_snapshot_result=callback
        accepted.set()
        if not mega.start():return {'state':'degraded','reason':'MEGA_WORKER_START_FAILED'}
        if result['seeded']:mega.snapshot_now('mini_app_seed')
        if mega.pending_restore():mega.snapshot_now('manual_restore')
        return dict(result,state='ready',reason='')
    except Exception as exc:return {'state':'degraded','reason':failure_reason(mega,exc)}
    finally:decision.set()


def failure_reason(worker, exc):
    # Only internal, bounded error categories, never credentials or raw stderr.
    reason=worker.setup_problem or (str(exc) if isinstance(exc,ColdRestoreError) else type(exc).__name__)
    return reason if re.fullmatch(r'[A-Za-z0-9_:\-]{1,100}',reason) else type(exc).__name__


def _contains_remote(local,remote):
    """Conservative row-subset check for modules NOT explicitly replaced.
    Local additions are OK; an absent/changed cloud row is not authorization.
    """
    from critical_sql import BUSINESS_TABLES,_ident
    with closing(sqlite3.connect(local.resolve().as_uri()+'?mode=ro',uri=True,timeout=3)) as db:
        db.execute('ATTACH DATABASE ? AS cloud',(remote.resolve().as_uri()+'?mode=ro',))
        for table in BUSINESS_TABLES[remote.stem]:
            name=_ident(table)
            if db.execute(f'SELECT * FROM cloud.{name} EXCEPT SELECT * FROM main.{name} LIMIT 1').fetchone():return False
    return True


def _verify_manual_base(mega, worker, stage, request):
    """Read the actual cloud in isolation, never overwrite live modules.
    An owner's strict restore authorizes only its explicitly replaced modules.
    All other remote data must still be present locally before publication.
    """
    allowed=set(request.get('modules',[]))
    remote_files=local_files(stage)
    floors=[]
    for remote in remote_files:
        name=remote.relative_to(stage).as_posix();local=mega.data_dir/name
        if not local.is_file():raise ColdRestoreError('MEGA_MANUAL_RESTORE_MISSING_REMOTE_MODULE')
        if name not in allowed and not _contains_remote(local,remote):
            raise ColdRestoreError('MEGA_MANUAL_RESTORE_REMOTE_DATA_CONFLICT')
        floors.append((local,_checkpoint(remote)))
    # New base must supersede remote tails/module bases even if the restored
    # archive has a lower SQLite journal sequence. No remote write occurs here.
    for local,floor in floors:
        with closing(sqlite3.connect(local,timeout=3)) as db:
            db.execute('BEGIN IMMEDIATE')
            if _checkpoint(local)<=floor:
                db.execute("UPDATE sqlite_sequence SET seq=? WHERE name='critical_events'",(floor+1,))
                if not db.execute("SELECT 1 FROM sqlite_sequence WHERE name='critical_events'").fetchone():
                    db.execute("INSERT INTO sqlite_sequence(name,seq) VALUES('critical_events',?)",(floor+1,))
            db.commit()


def reconnect_after_manual(mega):
    """Retry transport and verify remote history; no automatic live DB merge."""
    with mega.reconnect_lock:
        if mega._worker and mega._worker.is_alive():return True
        request=mega.pending_restore()
        if not mega.enabled or not request:return False
        worker=None
        try:
            with tempfile.TemporaryDirectory(prefix='mini_reconnect_',dir=mega.data_dir.parent) as tmp:
                stage=Path(tmp)/'remote';stage.mkdir()
                worker=new_mega(stage,mega.env)
                if not worker._setup():raise RuntimeError(worker.setup_problem)
                restore_from_mega(worker)
                with mega.restore_request_lock:
                    if mega.pending_restore()!=request:raise ColdRestoreError('MEGA_MANUAL_RESTORE_CHANGED')
                    _verify_manual_base(mega,worker,stage,request)
                    # Don't carry the previous base cursor into a replacement.
                    mega._rclone_env=worker._rclone_env;mega._rc=worker._rc
                    worker._rc=None
                    mega._active_stamp='';mega._snapshot_checkpoints={};mega._module_checkpoints={};mega._published_seq.clear()
                    mega.last_success=0;mega.last_full_uploaded=0;mega.setup_problem=''
                    if not mega.start():raise ColdRestoreError('MEGA_WORKER_START_FAILED')
                    mega.snapshot_now('manual_restore')
                LOG.info('MEGA reconnected after manual restore; priority snapshot queued')
                return True
        except Exception as exc:
            mega.setup_problem=failure_reason(worker or mega,exc)
            LOG.warning('MEGA reconnect deferred reason=%s',mega.setup_problem)
            return False
        finally:
            if worker and worker._rc is not None:worker._rc.close()


def request_snapshot(bot, modules=()):
    """Common successful manual restore hook for all formats and interfaces."""
    mega=bot.MEGA
    if not isinstance(mega,MegaSnapshots): # compatibility for injected test doubles
        mega.mark_dirty();mega.snapshot_now('manual_restore');return 'queued'
    try:state=mega.queue_restore_snapshot(modules)
    except Exception as exc:
        LOG.error('MEGA manual restore queue failed type=%s',type(exc).__name__)
        return 'queue_error'
    if state=='waiting_connection':start_reconnect(bot)
    return state


def start_reconnect(bot):
    mega=bot.MEGA
    with mega.restore_request_lock:
        if mega.reconnect_thread and mega.reconnect_thread.is_alive():return
        def run():
            delay=15
            while not mega.stop.is_set() and mega.pending_restore():
                if getattr(bot,'RESTORE_BUSY',set()) or getattr(bot,'RESTORE_ACTIVE_JOBS',{}):
                    mega.stop.wait(1);continue
                if reconnect_after_manual(mega):
                    bot.BOOT_RECOVERY_STATUS.update(state='ready',reason='',retry_seconds=0)
                    # Cloud is verified, but do not automatically start Google projection
                    # until the next normal boot; avoid exporting an incomplete ledger.
                    return
                bot.BOOT_RECOVERY_STATUS.update(state='degraded',reason=mega.setup_problem,retry_seconds=delay)
                mega.stop.wait(delay);delay=min(300,delay*2)
        mega.reconnect_thread=threading.Thread(target=run,daemon=True,name='mega-manual-reconnect')
        mega.reconnect_thread.start()


def snapshot_notice(state):
    return {'queued':' MEGA: срочный снимок поставлен в очередь; загрузка ещё не подтверждена.',
            'waiting_connection':' MEGA: снимок сохранён в очереди, повторяем подключение и проверку облака.',
            'disabled':' MEGA отключена; данные только локально.',
            'queue_error':' Внимание: не удалось сохранить заявку MEGA; данные только локально.'}[state]
