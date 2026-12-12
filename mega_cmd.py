"""MEGAcmd transport for the existing narrow backup interface.
The vendor client launches one server and reuses its authenticated session.
Never retry an ambiguous transfer or fall back to another transport here.
"""
import atexit
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import threading
import time
import render_memory

LOG=logging.getLogger('finance26.mega.cmd')
REMOTE='finance24:'
ROW=re.compile(r'^([d-][e-][pt-][si-])\s+(\d+|>999|-)\s+(\d+|-)\s+(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d|-)(?:\s+)(.+)$')

class MegaCMDListingError(ValueError):
    def __init__(self,code):
        self.code=code
        super().__init__(code)


class MegaCMDStartError(RuntimeError):
    """Public, credential-free reason for startup failures."""


def _bounded_int(value, default, low, high):
    try:return max(low,min(high,int(value)))
    except (ValueError,TypeError):return default


class MegaCMD:
    def __init__(self, env, email, password, session=''):
        self.home=tempfile.TemporaryDirectory(prefix='mega_cmd_home_')
        self.env={k:v for k,v in env.items() if k in {'PATH','LANG','LC_ALL','TZ','SSL_CERT_FILE','SSL_CERT_DIR','HTTPS_PROXY','HTTP_PROXY','NO_PROXY','https_proxy','http_proxy','no_proxy'}}
        self.env.update(HOME=self.home.name,LC_ALL='C.UTF-8',TZ='UTC',MEGACMD_JSON_LOGS='0')
        # Vendor logs remain in a private temporary home. Never print raw lines.
        if str(env.get('MEGACMD_DIAGNOSTICS','0')).lower() in ('1','true','yes','on'):
            self.env['MEGACMD_LOGLEVEL']='DEBUG'
        # Legacy elapsed-time cutoff is deliberately retired.
        self.login_timeout=None
        self._heartbeat_seconds=30
        self._stage_since=time.monotonic();self._last_heartbeat={};self.login_attempts=0;self.reused_sessions=0
        self._last_log_signature=None;self._last_log_change=time.monotonic()
        self.server_timeout=_bounded_int(env.get('MEGACMD_SERVER_TIMEOUT'),25,5,120)
        self.last_stage='idle';self.last_error=''
        self.email=email;self.password=password;self.session=session
        self._ready=False;self.starts=0;self._attempted=False;self._closed=False;self._lock=threading.Lock()
        atexit.register(self.close)

    @staticmethod
    def remote(value):
        if not value.startswith(REMOTE):raise ValueError('MEGACMD remote required')
        parts=value[len(REMOTE):].strip('/').split('/')
        if any(not p or p in ('.','..') or any(c in p for c in '*?[]\\\x00\n\r') for p in parts):
            raise ValueError('MEGACMD unsafe path')
        return '/'+ '/'.join(parts)

    @staticmethod
    def _diagnostic(raw):
        text=raw.lower()
        # Return only fixed labels, never contents of stdout, stderr or SDK logs.
        if any(x in text for x in ('multi-factor','multifactor','two-factor','two factor','mfa','2fa','auth-code','authentication code','api_emfa')):return 'MFA_REQUIRED_OR_REJECTED'
        if any(x in text for x in ('invalid password','invalid credentials','wrong password','incorrect password','invalid session','session expired','api_esid','api_enoent','email or password')):return 'CREDENTIALS_OR_SESSION_REJECTED'
        if any(x in text for x in ('too many requests','rate limit','api_eagain','api_etoomany')):return 'RATE_LIMIT_OR_RETRY'
        if any(x in text for x in ('could not resolve','couldn’t resolve',"couldn't resolve",'dns resolution','name resolution','curl error 6')):return 'DNS_FAILURE'
        if any(x in text for x in ('certificate','ssl error','tls error','ssl connect','curl error 60','curl error 35')):return 'TLS_FAILURE'
        if any(x in text for x in ('curlmsg_done with error 28','curl error 28','connection timed out','timeout was reached','failed to connect','network unreachable')):return 'NETWORK_TIMEOUT_OR_CONNECT_FAILURE'
        if any(x in text for x in ('fetch_nodes','fetchnodes','fetching nodes','fetch nodes','fetching the nodes')):return 'FETCH_NODES_OBSERVED'
        if any(x in text for x in ('login request','request (login)','request_login')):return 'LOGIN_REQUEST_OBSERVED'
        if any(x in text for x in ('server seems irresponsive','socket','could not initiate','couldn’t initiate',"couldn't initiate")):return 'LOCAL_SERVER_OR_IPC'
        return 'NO_SPECIFIC_VENDOR_REASON'

    def _startup_error(self, stage, exc):
        raw=b''
        for name in ('output','stdout','stderr'):
            value=getattr(exc,name,None)
            if isinstance(value,bytes):raw+=value[-16384:]+b'\n'
            elif isinstance(value,str):raw+=value[-16384:].encode('utf-8','replace')+b'\n'
        # MEGAcmd's official Linux log location. Bounded reads; no log export.
        try:
            with (Path(self.home.name)/'.megaCmd'/'megacmdserver.log').open('rb') as stream:
                stream.seek(max(0,os.fstat(stream.fileno()).st_size-65536));raw+=stream.read(65536)
        except OSError:pass
        hint=self._diagnostic(raw.decode('utf-8','replace'))
        prior=getattr(exc,'stderr',b'')
        if isinstance(prior,bytes):
            label=prior.decode('ascii','ignore')
            if label in ('MFA_REQUIRED_OR_REJECTED','CREDENTIALS_OR_SESSION_REJECTED','RATE_LIMIT_OR_RETRY','DNS_FAILURE','TLS_FAILURE','NETWORK_TIMEOUT_OR_CONNECT_FAILURE','FETCH_NODES_OBSERVED','LOGIN_REQUEST_OBSERVED','LOCAL_SERVER_OR_IPC'):hint=label
        kind='TIMEOUT' if isinstance(exc,subprocess.TimeoutExpired) else 'FAILED'
        self.last_error='MEGACMD_'+stage.upper()+'_'+kind
        LOG.error('MEGA CMD startup stage=%s result=%s hint=%s',stage,kind,hint)
        return MegaCMDStartError(self.last_error+':'+hint)

    def _startup_exec(self,stage,name,args,timeout):
        self.last_stage=stage;self._stage_since=time.monotonic();self._last_heartbeat={}
        LOG.info('MEGA CMD startup stage=%s timeout_s=%s',stage,timeout if timeout is not None else 'none')
        try:return self._exec(name,args,timeout)
        except (OSError,subprocess.SubprocessError) as exc:
            raise self._startup_error(stage,exc) from None

    def _heartbeat(self, child):
        # Read local counters only; never launch a parallel MEGA command during login.
        log=Path(self.home.name)/'.megaCmd'/'megacmdserver.log'
        hint='NO_SPECIFIC_VENDOR_REASON';signature=None
        try:
            with log.open('rb') as f:
                st=os.fstat(f.fileno());signature=(st.st_ino,st.st_size,st.st_mtime_ns)
                f.seek(max(0,st.st_size-32768));hint=self._diagnostic(f.read(32768).decode('utf-8','replace'))
        except OSError:pass
        changed=signature is not None and signature!=self._last_log_signature
        self._last_log_signature=signature
        if changed:self._last_log_change=time.monotonic()
        try:
            mem=render_memory.snapshot();rss=mem['processes']['megacmd'];current=mem['current'];oom=mem['events'].get('oom_kill')
        except Exception:rss=current=oom=None
        self._last_heartbeat={'elapsed_s':int(time.monotonic()-self._stage_since),'hint':hint,'log_changed':changed,
                              'megacmd_rss_bytes':rss,'container_memory_bytes':current,'oom_kill':oom,
                              'log_idle_s':int(time.monotonic()-max(self._stage_since,self._last_log_change))}
        LOG.info('MEGA CMD waiting stage=%s elapsed_s=%d hint=%s log_changed=%s megacmd_rss_bytes=%s container_memory_bytes=%s oom_kill=%s',
                 self.last_stage,self._last_heartbeat['elapsed_s'],hint,changed,rss,current,oom)

    def _wait_startup(self,name,args):
        # Polling is diagnostic only: it never kills an active login on a clock.
        # Spool output to private files so prolonged initialization cannot grow RAM.
        with tempfile.TemporaryFile(dir=self.home.name) as out, tempfile.TemporaryFile(dir=self.home.name) as err:
            with subprocess.Popen(['mega-'+name,*args],env=self.env,stdin=subprocess.DEVNULL,stdout=out,stderr=err) as child:
                while True:
                    try:child.wait(timeout=self._heartbeat_seconds);break
                    except subprocess.TimeoutExpired:self._heartbeat(child)
                def tail(f):
                    f.seek(max(0,os.fstat(f.fileno()).st_size-65536));return f.read(65536)
                return subprocess.CompletedProcess(['mega-'+name],child.returncode,tail(out),tail(err))

    def _exec(self, name, args, timeout):
        start=time.monotonic()
        try:
            r=self._wait_startup(name,args) if timeout is None else subprocess.run(['mega-'+name,*args],env=self.env,stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=timeout,check=False)
        except subprocess.TimeoutExpired as exc:
            # Preserve bounded private output for classification at startup only.
            clean=subprocess.TimeoutExpired(['mega-'+name],timeout)
            if name in ('version','login','whoami'):
                clean.output=exc.output;clean.stderr=exc.stderr
            raise clean from None
        except OSError:
            raise subprocess.CalledProcessError(1,['mega-'+name],stderr=b'MEGACMD binary or connection unavailable') from None
        finally:
            LOG.info('MEGA CMD operation=%s elapsed_ms=%d',name,int((time.monotonic()-start)*1000))
        if r.returncode:
            # Never expose login command arguments or raw vendor diagnostics.
            raw=(r.stderr+r.stdout).decode('utf-8','replace').lower()
            # MEGAcmd returns its signed MCMD_NOTFOUND=-53 as exit status
            # 203 on Linux. Trust this explicit code even when vendor text is
            # absent. Do NOT treat unknown/permission errors as empty folders.
            if name=='whoami' and (r.returncode in (-57,57,199) or 'not logged in' in raw or 'not logged into' in raw):reason=b'MEGACMD_NOT_LOGGED_IN'
            elif r.returncode in (-57,57,199):
                reason=b'authentication failed or access denied';self._ready=False
            elif name in ('ls','get','find') and r.returncode in (-53,53,203):reason=b'remote not found'
            elif any(x in raw for x in ('not logged in','not authorized','invalid password','invalid credentials','login failed','access denied','permission denied','mfa','authentication')):
                reason=b'authentication failed or access denied'
                if any(x in raw for x in ('not logged in','not logged into','invalid session','session expired')):self._ready=False
            elif any(x in raw for x in ("couldn't find",'not found','does not exist','no such file')) and name!='login':reason=b'remote not found'
            elif name=='mkdir' and ('folder already exists' in raw or 'directory already exists' in raw):reason=b'MEGACMD_FOLDER_ALREADY_EXISTS'
            elif any(x in raw for x in ('quota','too many requests','rate limit')):reason=b'quota exceeded or rate limit'
            elif any(x in raw for x in ('timeout','connection','network')):reason=b'network timeout'
            else:reason=b'MEGACMD operation failed'
            LOG.warning('MEGA CMD failed operation=%s exit=%d category=%s',name,r.returncode,reason.decode('ascii'))
            if name in ('version','login','whoami'):
                hint=self._diagnostic(raw)
                if hint!='NO_SPECIFIC_VENDOR_REASON' and reason!=b'MEGACMD_NOT_LOGGED_IN':reason=hint.encode('ascii')
            raise subprocess.CalledProcessError(r.returncode,['mega-'+name],stderr=reason)
        return r.stdout

    def _check_identity(self, raw):
        match=re.search(rb'^Account e-mail:\s*([^\s]+)\s*$',raw,re.M|re.I)
        if not match:raise MegaCMDStartError('MEGACMD_SESSION_IDENTITY_UNVERIFIED')
        if self.email and match.group(1).decode('utf-8','replace').casefold()!=self.email.casefold():
            raise MegaCMDStartError('MEGACMD_SESSION_ACCOUNT_MISMATCH')

    def ensure_started(self):
        if self._ready:return
        # Only protects the one session initialization; never used for SQLite/UI.
        with self._lock:
            if self._ready:return
            if self._closed:raise MegaCMDStartError('MEGACMD_CLOSED')
            self._attempted=True
            self._startup_exec('server','version',[],self.server_timeout)
            # A server may be resuming an existing session. Do not launch a new
            # login on a slow or ambiguous whoami result. Only a positive guest
            # response is a reason to authenticate again.
            self.last_stage='session_probe';self._stage_since=time.monotonic()
            try:
                identity=self._exec('whoami',[],None)
            except subprocess.CalledProcessError as exc:
                if exc.stderr!=b'MEGACMD_NOT_LOGGED_IN':raise self._startup_error('session_check',exc) from None
            except (OSError,subprocess.SubprocessError) as exc:
                raise self._startup_error('session_check',exc) from None
            else:
                self._check_identity(identity)
                self.reused_sessions+=1
                self._ready=True;self.last_stage='ready';self.last_error=''
                LOG.info('MEGA CMD existing session reused logins=%d',self.starts)
                return
            args=[self.session] if self.session else [self.email,self.password]
            if not self.session and not (self.email and self.password):
                raise MegaCMDStartError('MEGACMD_PASSWORD_OR_SESSION_REQUIRED')
            self.login_attempts+=1
            LOG.info('MEGA CMD authentication mode=%s attempt=%d', 'session' if self.session else 'password',self.login_attempts)
            self._startup_exec('login','login',args,None)
            self._check_identity(self._startup_exec('session_check','whoami',[],None))
            self.starts+=1
            self._ready=True;self.last_stage='ready';self.last_error=''
            LOG.info('MEGA CMD ready starts=%d',self.starts)

    def close(self):
        if self._closed:return
        self._closed=True
        if self._attempted:
            try:self._exec('quit',[],5)
            except Exception:pass
        self._ready=False
        self.home.cleanup();self.password='';self.session=''

    def status(self):return {'running':self._ready,'starts':self.starts,'login_attempts':self.login_attempts,'reused_sessions':self.reused_sessions,'stage':self.last_stage,'stage_elapsed_s':int(time.monotonic()-self._stage_since) if not self._ready else 0,'last_error':self.last_error,'heartbeat':dict(self._last_heartbeat)}

    @staticmethod
    def parse_listing(raw, *, allow_duplicates=False, handles=False, remote=None):
        result=[];seen=set();header=False;heading=False
        headings=set()
        if remote:
            normalized=remote.rstrip('/')
            headings={normalized+':',normalized+'/:',normalized.lstrip('/')+':',normalized.lstrip('/')+'/:'}
        for index,line in enumerate(raw.decode('utf-8','strict').splitlines()):
            line=line.strip()
            if not line:continue
            if re.fullmatch(r'FLAGS\s+VERS\s+SIZE\s+DATE(?:\s+HANDLE)?\s+NAME',line):
                if header or result:raise MegaCMDListingError('MEGACMD_LIST_FORMAT')
                header=True;continue
            if line in headings and not heading and not result:
                heading=True;continue
            m=ROW.fullmatch(line)
            if not m:
                columns=line.split(maxsplit=4)
                LOG.warning('MEGA CMD unknown row index=%d chars=%d colon_suffix=%s path_prefix=%s',index,len(line),line.endswith(':'),line.startswith('/'))
                # Safe format diagnostics: never output raw names or handles.
                LOG.warning('MEGA CMD invalid row shape fields=%d flags_ok=%s versions_ok=%s size_ok=%s date_ok=%s',len(columns),bool(columns and re.fullmatch(r'[d-][e-][pt-][si-]',columns[0])),bool(len(columns)>1 and re.fullmatch(r'\d+|>999|-',columns[1])),bool(len(columns)>2 and re.fullmatch(r'\d+|-',columns[2])),bool(len(columns)>3 and re.fullmatch(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d|-',columns[3])))
                raise MegaCMDListingError('MEGACMD_LIST_FORMAT')
            flags,vers,size,stamp,name=m.groups()
            handle=''
            if handles:
                hm=re.fullmatch(r'(H:[A-Za-z0-9_-]{8}) (.+)',name)
                if not hm:
                    LOG.warning('MEGA CMD invalid row shape handle_or_name_missing=True')
                    raise MegaCMDListingError('MEGACMD_LIST_FORMAT')
                handle,name=hm.groups()
            if not name or '/' in name or name in ('.','..') or name=='CRYPTO_ERROR':
                raise MegaCMDListingError('MEGACMD_LIST_FORMAT')
            if name in seen and not allow_duplicates:raise MegaCMDListingError('MEGACMD_DUPLICATE_NODES')
            seen.add(name)
            item={'Path':name,'Name':name,'IsDir':flags.startswith('d'),'Size':int(size) if size.isdigit() else 0,'ModTime':stamp}
            if handle:item['_handle']=handle
            result.append(item)
        if not header:raise MegaCMDListingError('MEGACMD_LIST_FORMAT')
        return result

    def _duplicate_digest(self,item,timeout):
        # Fetch by immutable node handle, never by ambiguous name. No remote
        # writes, renames or deletes. Bounds apply to exceptional duplicates only.
        with tempfile.TemporaryDirectory(prefix='mega_cmd_duplicate_') as tmp:
            try:self._exec('get',[item['_handle'],tmp],timeout)
            except (subprocess.SubprocessError,OSError):
                # A disappearing duplicate is not a missing directory; do not
                # let recovery interpret it as an empty critical journal.
                raise MegaCMDListingError('MEGACMD_DUPLICATE_UNVERIFIED') from None
            files=list(Path(tmp).iterdir())
            if len(files)!=1 or not files[0].is_file() or files[0].name!=item['Name'] or files[0].stat().st_size!=item['Size']:
                raise MegaCMDListingError('MEGACMD_DUPLICATE_UNVERIFIED')
            h=hashlib.sha256()
            with files[0].open('rb') as src:
                for block in iter(lambda:src.read(256*1024),b''):h.update(block)
            return h.digest()

    def _list(self, remote, recurse, timeout, kind=None):
        # Use vendor handles to distinguish genuine duplicate nodes from a
        # different textual listing format. All names remain directory-relative.
        try:
            raw=self._exec('ls',['-l','--show-handles','--time-format=ISO6081_WITH_TIME',remote.rstrip('/')+'/'],timeout)
            rows=self.parse_listing(raw,allow_duplicates=True,handles=True,remote=remote)
            groups={}
            for item in rows:groups.setdefault(item['Path'],[]).append(item)
            result=[];checked=0
            for group in groups.values():
                # A name shared by a file and folder is ambiguous even for
                # filtered lists, since subsequent literal paths may resolve either.
                if len(group)>1 and len({x['IsDir'] for x in group})>1:
                    raise MegaCMDListingError('MEGACMD_DUPLICATE_NODES')
                item=group[0]
                if kind=='dirs' and not item['IsDir'] or kind=='files' and item['IsDir']:continue
                if len(group)>1:
                    if item['IsDir'] or len({x['Size'] for x in group})!=1:
                        raise MegaCMDListingError('MEGACMD_DUPLICATE_NODES')
                    if item['Size']>16*1024*1024 or checked+len(group)>32:
                        raise MegaCMDListingError('MEGACMD_DUPLICATE_UNVERIFIED')
                    if len({self._duplicate_digest(x,timeout) for x in group})!=1:
                        raise MegaCMDListingError('MEGACMD_DUPLICATE_CONTENT_CONFLICT')
                    checked+=len(group)
                    LOG.info('MEGA CMD identical duplicate files verified copies=%d bytes=%d',len(group),item['Size'])
                result.append({k:v for k,v in item.items() if k!='_handle'})
        except (MegaCMDListingError,UnicodeError) as exc:
            code=exc.code if isinstance(exc,MegaCMDListingError) else 'MEGACMD_LIST_FORMAT'
            # No raw node names, handles or output in logs. Report the shape of
            # invalid rows so future vendor format changes can be investigated.
            if code=='MEGACMD_LIST_FORMAT':
                lines=raw.decode('utf-8','replace').splitlines()
                LOG.warning('MEGA CMD listing format rejected rows=%d bytes=%d',len(lines),len(raw))
            else:LOG.warning('MEGA CMD listing rejected reason=%s',code)
            raise subprocess.CalledProcessError(1,['mega-ls'],stderr=code.encode('ascii')) from None
        if recurse:
            for item in list(result):
                if item['IsDir']:
                    for child in self._list(self.remote(REMOTE+remote.rstrip('/')+'/'+item['Path']),True,timeout):
                        result.append(dict(child,Path=item['Path']+'/'+child['Path']))
        return result

    def _download(self,remote,dest,timeout,folder=False):
        dest=Path(dest);dest.parent.mkdir(parents=True,exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='mega_cmd_get_',dir=str(dest.parent)) as tmp:
            self._exec('get',[remote,tmp],timeout)
            src=Path(tmp)/remote.rsplit('/',1)[-1]
            if folder:
                if not src.is_dir() or dest.exists():raise OSError('MEGACMD directory download invalid')
                src.rename(dest)
            else:
                if not src.is_file():raise OSError('MEGACMD file download invalid')
                os.replace(src,dest)

    def _upload(self,src,dest,timeout):
        parent,name=dest.rsplit('/',1)
        # put uploads under the local basename; stage exactly the final name.
        with tempfile.TemporaryDirectory(prefix='mega_cmd_put_') as tmp:
            target=Path(tmp)/name
            try:os.link(src,target)
            except OSError:shutil.copyfile(src,target)
            self._exec('put',['-c',str(target),parent+'/'],timeout)

    def _archive_parent_items(self,parent,timeout):
        """List once on the usual path; create only a genuinely missing folder.

        MEGAcmd mkdir -p is not GNU mkdir -p (vendor issue #1120).
        A concurrent creator can still win after our initial read. Verify the
        exact directory in its parent before accepting an ambiguous mkdir 54.
        Never ignore permission/network failures or overwrite a destination.
        """
        try:
            return self._list(parent,False,timeout)
        except subprocess.CalledProcessError as exc:
            if exc.stderr!=b'remote not found':raise
        try:
            self._exec('mkdir',['-p',parent],timeout)
        except subprocess.CalledProcessError as exc:
            known_exists=exc.stderr==b'MEGACMD_FOLDER_ALREADY_EXISTS'
            ambiguous_54=exc.returncode in (-54,54,202) and exc.stderr==b'MEGACMD operation failed'
            if not (known_exists or ambiguous_54):raise
            grandparent,basename=parent.rsplit('/',1)
            matches=[item for item in self._list(grandparent or '/',False,timeout) if item['Path']==basename]
            if len(matches)!=1 or not matches[0]['IsDir']:raise
            LOG.info('MEGA CMD archive parent already exists; verified directory')
        return self._list(parent,False,timeout)

    def run(self,cmd,*,timeout=120,stdout=None,stderr=None,capture_output=False,text=False,check=True,env=None):
        methods={'copyto','moveto','copy','cat','lsf','lsjson','mkdir','deletefile'}
        args=list(cmd[1:]);i=next(i for i,a in enumerate(args) if a in methods);method=args[i];rest=args[i+1:];out=b''
        try:
            self.ensure_started()
            if method in ('lsf','lsjson'):
                recurse=('--recursive' in args or '-R' in args) and '--max-depth' not in args
                kind=None if recurse else ('dirs' if '--dirs-only' in args else 'files' if '--files-only' in args else None)
                items=self._list(self.remote(rest[-1]),recurse,timeout,kind)
                if '--dirs-only' in args:items=[x for x in items if x['IsDir']]
                if '--files-only' in args:items=[x for x in items if not x['IsDir']]
                if method=='lsf':out=''.join(x['Path']+('/' if x['IsDir'] else '')+'\n' for x in items).encode()
                else:out=json.dumps(items,ensure_ascii=False).encode()
            elif method=='mkdir':self._archive_parent_items(self.remote(rest[-1]),timeout)
            elif method=='deletefile':self._exec('rm',[self.remote(rest[-1])],timeout)
            elif method=='copyto':
                src,dst=rest[:2]
                if src.startswith(REMOTE) and not dst.startswith(REMOTE):self._download(self.remote(src),dst,timeout)
                elif dst.startswith(REMOTE) and not src.startswith(REMOTE):self._upload(src,self.remote(dst),timeout)
                else:raise ValueError('MEGACMD unsupported copy direction')
            elif method=='copy':self._download(self.remote(rest[0]),rest[1],timeout,folder=True)
            elif method=='cat':
                with tempfile.TemporaryDirectory(prefix='mega_cmd_cat_') as tmp:
                    f=Path(tmp)/'file';self._download(self.remote(rest[0]),f,timeout)
                    if stdout is not None and hasattr(stdout,'write'):
                        with f.open('rb') as inp:shutil.copyfileobj(inp,stdout,256*1024)
                    else:
                        if f.stat().st_size>2*1024*1024:raise ValueError('MEGACMD cat too large')
                        out=f.read_bytes()
            elif method=='moveto':
                src,dst=map(self.remote,rest[:2]);parent,name=dst.rsplit('/',1)
                # Never move a folder INTO an already existing same-name folder.
                if any(x['Path']==name for x in self._archive_parent_items(parent,timeout)):
                    raise ValueError('MEGACMD archive target already exists')
                self._exec('mv',[src,dst],timeout)
            return subprocess.CompletedProcess(cmd,0,stdout=out.decode('utf-8') if text else out,stderr='' if text else b'')
        except (ValueError,OSError,UnicodeError) as exc:
            raise subprocess.CalledProcessError(1,['mega-cmd',method],stderr=b'MEGACMD adapter or local file failed') from None
