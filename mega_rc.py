"""Persistent authenticated rclone daemon, private to this container.

Only the process lifecycle is serialized. RC operations run independently in
caller worker threads; no lock covers MEGA network I/O. No implicit CLI retry.
"""
import atexit
import base64
import http.client
import json
import logging
import os
from pathlib import Path
import secrets
import socket
import subprocess
import tempfile
import threading
import time

LOG = logging.getLogger('finance26.mega.rc')

class RcloneRC:
    def __init__(self, binary, env):
        self.binary = binary
        self.env = dict(env)
        self._lock = threading.Lock()
        self._session = None
        self._process = None
        self._port = None
        self._auth = None
        self.starts = 0
        atexit.register(self.close)

    def _request(self, session, method, params, timeout):
        proc, port, auth = session
        if proc.poll() is not None:
            raise OSError('rclone daemon stopped')
        conn = http.client.HTTPConnection('127.0.0.1', port, timeout=max(0.1, timeout))
        try:
            conn.request('POST', '/' + method, json.dumps(params).encode(),
                         {'Authorization': auth, 'Content-Type': 'application/json'})
            response = conn.getresponse()
            raw = response.read(32 * 1024 * 1024 + 1)
            if len(raw) > 32 * 1024 * 1024:
                raise OSError('rclone response too large')
            if response.status >= 300:
                raise subprocess.CalledProcessError(1, ['rclone-rc',method], stderr=raw)
            obj = json.loads(raw)
            if not isinstance(obj, dict):
                raise OSError('invalid rclone response')
            return obj
        finally:
            conn.close()

    def ensure_started(self):
        # Existing authenticated sessions need no lifecycle lock.
        session=self._session
        if session is not None and session[0].poll() is None:return session
        # Only local process creation/health handshake, never remote login.
        with self._lock:
            if self._process is not None and self._process.poll() is None:
                return self._session
            with socket.socket() as sock:
                sock.bind(('127.0.0.1', 0))
                port = sock.getsockname()[1]
            password = secrets.token_urlsafe(32)
            auth = 'Basic ' + base64.b64encode(('bot:' + password).encode()).decode()
            env = dict(self.env, RCLONE_RC_USER='bot', RCLONE_RC_PASS=password)
            started = time.monotonic()
            proc = subprocess.Popen([self.binary, 'rcd', '--rc-addr', f'127.0.0.1:{port}',
                '--ask-password=false', '--fs-cache-expire-duration=24h',
                '--transfers=2', '--checkers=2', '--buffer-size=1M', '--retries=1',
                '--low-level-retries=1', '--contimeout=10s', '--timeout=60s'],
                env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL)
            session = (proc, port, auth)
            try:
                deadline = time.monotonic() + 10
                while time.monotonic() < deadline:
                    if proc.poll() is not None:
                        raise OSError('rclone daemon exited during start')
                    try:
                        info = self._request(session,'core/version',{},0.5)
                        if not info.get('version'):
                            raise OSError('rclone version missing')
                        break
                    except (OSError, http.client.HTTPException, ValueError, subprocess.CalledProcessError):
                        time.sleep(0.1)
                else:
                    raise OSError('rclone daemon startup timeout')
            except BaseException:
                self._terminate(proc)
                raise
            self._process, self._port, self._auth = session
            self._session = session
            self.starts += 1
            LOG.info('MEGA RCD ready starts=%d startup_ms=%d',self.starts,int((time.monotonic()-started)*1000))
            return session

    @staticmethod
    def _terminate(proc):
        if proc is None or proc.poll() is not None:return
        proc.terminate()
        try:proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            proc.kill();proc.wait(timeout=2)

    def close(self):
        with self._lock:
            proc=self._process
            self._session=None
            self._process=None
            self._terminate(proc)

    def status(self):
        proc = self._process
        return {'running': bool(proc is not None and proc.poll() is None),'starts':self.starts}

    def call(self, method, params, timeout, *, job=False, fast_ack=False):
        start=time.monotonic()
        session=self.ensure_started()
        try:
            if not job:
                return self._request(session,method,params,timeout)
            deadline=time.monotonic()+timeout
            result=self._request(session,method,dict(params,_async=True),min(10,timeout))
            jobid=result['jobid']; execution=result.get('executeId')
            try:
                delay=0.06 if fast_ack else 0.15
                max_delay=0.15 if fast_ack else 0.75
                while time.monotonic()<deadline:
                    status=self._request(session,'job/status',{'jobid':jobid},min(5,max(0.1,deadline-time.monotonic())))
                    if execution and status.get('executeId')!=execution:
                        raise OSError('rclone job instance changed')
                    if status.get('finished'):
                        if not status.get('success'):
                            raise subprocess.CalledProcessError(1,['rclone-rc',method],stderr=str(status.get('error','')).encode())
                        return status.get('output') or {}
                    time.sleep(min(delay,max(0,deadline-time.monotonic())))
                    delay=min(max_delay,delay*1.5)
                raise subprocess.TimeoutExpired(['rclone-rc',method],timeout)
            except (OSError, http.client.HTTPException, ValueError, subprocess.TimeoutExpired):
                # Cancellation is best effort; NEVER acknowledge a job without a
                # successful completion and never retry it automatically here.
                try:self._request(session,'job/stop',{'jobid':jobid},2)
                except Exception:pass
                raise
        except (OSError,http.client.HTTPException,ValueError,KeyError) as exc:
            # Do not include raw exception text/URL/credentials in app logs.
            raise subprocess.CalledProcessError(1,['rclone-rc',method],stderr=b'connection reset or timeout in RCD') from None
        finally:
            from mini_diag import sample
            elapsed=(time.monotonic()-start)*1000
            sample('mega',elapsed)
            LOG.info('MEGA RCD operation=%s elapsed_ms=%d',method,int(elapsed))

    @staticmethod
    def _split(path):
        if path.startswith('finance24:'):
            return 'finance24:',path[len('finance24:'):].lstrip('/')
        # Same local filesystem root across operations; no per-temp-dir cache.
        return '/',str(Path(path).absolute()).lstrip('/')

    def _copy_file(self,src,dst,timeout,move=False):
        sf,sr=self._split(src); df,dr=self._split(dst)
        # Fast checks query the local RCD job registry, not MEGA. Keep the
        # original job completion, timeout, cancellation and execution-ID checks.
        fast_ack=not move and sf=='/' and df=='finance24:' and '/critical_v2/' in dr
        return self.call('operations/movefile' if move else 'operations/copyfile',
                         {'srcFs':sf,'srcRemote':sr,'dstFs':df,'dstRemote':dr},timeout,job=True,fast_ack=fast_ack)

    @staticmethod
    def _relative_listing(obj, remote, *, recurse):
        """RC Path is fs-root-relative; CLI Path is listing-root-relative.

        Keep the same cached fs (finance24: or /) for every operation. Strip
        exactly the requested directory prefix, never basename: recursive
        restore needs chat/module relative paths. Fail closed on mismatches.
        """
        items=obj.get('list')
        if not isinstance(items,list):raise ValueError('RCD invalid directory listing')
        prefix=remote.rstrip('/')
        prefix=prefix+'/' if prefix else ''
        out=[]
        for item in items:
            if not isinstance(item,dict) or not isinstance(item.get('Path'),str):
                raise ValueError('RCD invalid listing entry')
            path=item['Path']
            if not path.startswith(prefix):raise ValueError('RCD listing outside requested directory')
            rel=path[len(prefix):]
            if not rel or any(part in ('','.','..') for part in rel.split('/')):
                raise ValueError('RCD invalid relative listing path')
            if not recurse and '/' in rel:raise ValueError('RCD unexpected nested listing path')
            out.append(dict(item,Path=rel))
        return out

    def run(self,cmd,*,timeout=120,stdout=None,stderr=None,capture_output=False,text=False,check=True,env=None):
        """Narrow adapter for the existing MEGA transport commands only."""
        args=list(cmd[1:]); methods={'copyto','moveto','copy','cat','lsf','lsjson','mkdir','deletefile'}
        try:index=next(i for i,a in enumerate(args) if a in methods)
        except StopIteration:raise ValueError('Unsupported MEGA transport command') from None
        method=args[index]; rest=args[index+1:]; output=b''
        if method in ('lsf','lsjson'):
            fs,remote=self._split(rest[-1]); opts={'recurse': ('--recursive' in args or '-R' in args) and '--max-depth' not in args}
            opts.update(dirsOnly='--dirs-only' in args,filesOnly='--files-only' in args)
            obj=self.call('operations/list',{'fs':fs,'remote':remote,'opt':opts},timeout)
            items=self._relative_listing(obj,remote,recurse=opts['recurse'])
            if method=='lsjson':output=json.dumps(items,ensure_ascii=False).encode()
            else:output=''.join(str(x['Path'])+('/' if x.get('IsDir') else '')+'\n' for x in items).encode()
        elif method in ('mkdir','deletefile'):
            fs,remote=self._split(rest[-1]);self.call('operations/'+method,{'fs':fs,'remote':remote},timeout)
        elif method=='copyto':
            self._copy_file(rest[0],rest[1],timeout)
        elif method=='moveto':
            # Snapshot directories have no extension; journal files have .gz or .json.
            if rest[0].endswith(('.gz','.json')):
                self._copy_file(rest[0],rest[1],timeout,move=True)
            else:
                self.call('sync/move',{'srcFs':rest[0],'dstFs':rest[1],
                    'deleteEmptySrcDirs':True,'createEmptySrcDirs':True},timeout,job=True)
        elif method=='copy':
            self.call('sync/copy',{'srcFs':rest[0],'dstFs':rest[1]},timeout,job=True)
        elif method=='cat':
            # RC reads directly to a temporary local file, not through base64 JSON.
            with tempfile.TemporaryDirectory(prefix='mega_rc_read_') as tmp:
                path=Path(tmp)/'object'
                self._copy_file(rest[0],str(path),timeout)
                if stdout is not None and hasattr(stdout,'write'):
                    with path.open('rb') as f:
                        import shutil
                        shutil.copyfileobj(f,stdout,256*1024)
                else:
                    if path.stat().st_size>2*1024*1024:
                        raise ValueError('RCD cat response too large')
                    output=path.read_bytes()
        return subprocess.CompletedProcess(cmd,0,stdout=output.decode('utf-8') if text else output,stderr='' if text else b'')


def local_preflight(binary='rclone'):
    """Docker build-time smoke test using the REAL binary, no MEGA credentials.

    Proves HTTP auth, async job completion and RC API contract against local files.
    The MEGA backend itself still needs a real-account test after deploy.
    """
    env={key:os.environ[key] for key in ('PATH','HOME','TMPDIR','LANG') if key in os.environ}
    env['RCLONE_CONFIG']='/dev/null'
    rc=RcloneRC(binary,env)
    try:
        with tempfile.TemporaryDirectory(prefix='rc_build_preflight_') as folder:
            base=Path(folder);src=base/'input';src.mkdir();(src/'sample').write_bytes(b'rc-preflight')
            session=rc.ensure_started()
            con=http.client.HTTPConnection('127.0.0.1',session[1],timeout=3)
            try:
                con.request('POST','/operations/list',json.dumps({'fs':'/','remote':str(src).lstrip('/')}),{'Content-Type':'application/json'})
                if con.getresponse().status!=401:raise RuntimeError('RCD_AUTH_PREFLIGHT_FAILED')
            finally:con.close()
            rc.run([binary,'copyto',str(src/'sample'),str(base/'single')],timeout=10)
            if (base/'single').read_bytes()!=b'rc-preflight':raise RuntimeError('RCD_COPY_PREFLIGHT_FAILED')
            # Exercise the same adapter used by browser, journal and recovery.
            nested=src/'chat_123';nested.mkdir();(nested/'finance.sqlite3.gz').write_bytes(b'backup')
            raw=rc.call('operations/list',{'fs':'/','remote':str(src).lstrip('/'),'opt':{'filesOnly':True}},10)
            expected_raw=str(src/'sample').lstrip('/')
            if [x['Path'] for x in raw['list']]!=[expected_raw]:
                raise RuntimeError('RCD_RAW_LIST_PREFLIGHT_FAILED: '+repr([x.get('Path') for x in raw['list']]))
            def listed(*args):
                return rc.run([binary,*args,str(src)],timeout=10,text=True).stdout
            if listed('lsf','--files-only','--max-depth','1').splitlines()!=['sample']:
                raise RuntimeError('RCD_LSF_PREFLIGHT_FAILED')
            if listed('lsf','--dirs-only','--max-depth','1').splitlines()!=['chat_123/']:
                raise RuntimeError('RCD_DIRS_PREFLIGHT_FAILED')
            shallow=json.loads(listed('lsjson','--max-depth','1'))
            if sorted(x['Path'] for x in shallow)!=['chat_123','sample']:
                raise RuntimeError('RCD_LIST_PREFLIGHT_FAILED: '+repr(shallow))
            deep=json.loads(listed('lsjson','--recursive'))
            if sorted(x['Path'] for x in deep)!=['chat_123','chat_123/finance.sqlite3.gz','sample']:
                raise RuntimeError('RCD_RECURSIVE_LIST_PREFLIGHT_FAILED: '+repr(deep))
            if rc.run([binary,'cat',str(nested/'finance.sqlite3.gz')],timeout=10).stdout!=b'backup':
                raise RuntimeError('RCD_CAT_PREFLIGHT_FAILED')
            rc.run([binary,'copy',str(src),str(base/'copy')],timeout=10)
            rc.run([binary,'moveto',str(base/'copy'),str(base/'archive')],timeout=10)
            if (base/'archive/sample').read_bytes()!=b'rc-preflight':raise RuntimeError('RCD_MOVE_PREFLIGHT_FAILED')
            if rc.starts!=1:raise RuntimeError('RCD_REUSE_PREFLIGHT_FAILED')
    finally:rc.close()
    print('RCD_LOCAL_PREFLIGHT_OK',flush=True)
