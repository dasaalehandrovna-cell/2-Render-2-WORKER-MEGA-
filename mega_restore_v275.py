"""Fail-closed, cold-start recovery from MEGA: complete base then ordered row deltas.

Never restores over an existing local SQLite store. Data is verified in a sibling
staging tree and published as one directory rename while webhooks are gated.
All calls run on the boot thread, never on financial message processing.
"""
import gzip
from contextlib import closing
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import tempfile
from datetime import datetime, timezone
from critical_recovery import replay_one, read_envelope, MAX_DB_BYTES, CriticalReplayError

LOG=logging.getLogger('finance27.mega.restore')
SNAP_RE=re.compile(r'^\d{8}T\d{6}Z_[0-9a-f]{8}$')
CHAT_RE=re.compile(r'^chat_-?\d+$')
ALLOWED={'finance','forwarding','ui'}

class ColdRestoreError(RuntimeError):pass


def _run(mega, args, *, binary=False, missing_ok=False, limit=None):
    try:
        res=mega._run_rclone([mega.rclone,'--ask-password=false',*args],
            env=mega._rclone_env, stdout=subprocess.PIPE,stderr=subprocess.PIPE,
            timeout=mega.timeout,check=True)
    except subprocess.CalledProcessError as e:
        from mega_backup import _rclone_failure_category
        reason=_rclone_failure_category(e)
        if missing_ok and reason=='REMOTE_NOT_FOUND':return b'' if binary else ''
        LOG.warning('MEGA recovery remote operation=%s transport=%s result=%s',next((a for a in args if a in ('lsf','lsjson','copy','copyto','cat')),'unknown'),getattr(mega,'transport','unknown'),reason)
        raise ColdRestoreError('MEGA_RESTORE_'+reason) from None
    except (OSError,subprocess.TimeoutExpired) as e:
        raise ColdRestoreError('MEGA_RESTORE_'+type(e).__name__.upper()) from None
    if limit is not None and len(res.stdout)>limit:
        raise ColdRestoreError('MEGA_RESTORE_RESPONSE_TOO_LARGE')
    return res.stdout if binary else res.stdout.decode('utf-8','replace')


def _lsf(mega, remote, directories=False):
    args=['lsf','--dirs-only' if directories else '--files-only','--max-depth','1',remote]
    return [line.strip().rstrip('/') for line in _run(mega,args,missing_ok=True).splitlines() if line.strip()]


def _read_json(mega, remote):
    raw=_run(mega,['cat',remote],binary=True,limit=2*1024*1024)
    try:return json.loads(raw)
    except (ValueError,UnicodeError):raise ColdRestoreError('MEGA_MANIFEST_INVALID') from None


def _download(mega, remote, local):
    _run(mega,['--transfers=1','--checkers=1','--retries=1',
               'copyto',remote,str(local)])


def _safe_items_from_manifest(obj,stamp):
    if not isinstance(obj,dict) or obj.get('kind')!='pereprava_snapshot_v2' or obj.get('stamp')!=stamp or not obj.get('complete'):
        raise ColdRestoreError('MEGA_SNAPSHOT_MANIFEST_INVALID')
    files=obj.get('files')
    if not isinstance(files,list) or not files or len(files)>1500:
        raise ColdRestoreError('MEGA_SNAPSHOT_FILE_COUNT_INVALID')
    result=[];seen=set()
    for item in files:
        if not isinstance(item,dict):raise ColdRestoreError('MEGA_SNAPSHOT_FILE_INVALID')
        rel=item.get('path')
        match=re.fullmatch(r'(chat_-?\d+)/(finance|forwarding|ui)\.sqlite3\.gz',str(rel))
        if not match or rel in seen or not re.fullmatch('[0-9a-f]{64}',str(item.get('sha256',''))):
            raise ColdRestoreError('MEGA_SNAPSHOT_PATH_OR_HASH_INVALID')
        size=item.get('size');checkpoint=item.get('checkpoint')
        if not isinstance(size,int) or size<=0 or size>MAX_DB_BYTES or not isinstance(checkpoint,int) or checkpoint<0:
            raise ColdRestoreError('MEGA_SNAPSHOT_FILE_META_INVALID')
        seen.add(rel);result.append(item)
    return result


def _candidate_snapshot(mega,root,stamp):
    base=f'{root}/{stamp}'
    names=_lsf(mega,base)
    if 'manifest.json' in names:
        return _safe_items_from_manifest(_read_json(mega,base+'/manifest.json'),stamp),True
    # Older 2.7.4 snapshots had no commit marker. Recover only after validating
    # all SQLite files; they cannot offer the same completeness guarantee.
    listing=_run(mega,['lsjson','--recursive',base],limit=4*1024*1024,missing_ok=True)
    try:items=json.loads(listing)
    except ValueError:raise ColdRestoreError('MEGA_LEGACY_LIST_INVALID') from None
    result=[]
    if not isinstance(items,list):raise ColdRestoreError('MEGA_LEGACY_LIST_INVALID')
    for item in items:
        if not isinstance(item,dict) or item.get('IsDir'):continue
        rel=item.get('Path','')
        if re.fullmatch(r'chat_-?\d+/(finance|forwarding|ui)\.sqlite3\.gz',rel):
            result.append({'path':rel,'size':int(item.get('Size') or 0),
                           'checkpoint':0,'sha256':''})
    if not result:raise ColdRestoreError('MEGA_LEGACY_SNAPSHOT_EMPTY')
    LOG.warning('Legacy MEGA snapshot has no completion manifest: validating each SQLite file')
    return result,False


def _inflate(source,dest):
    total=0
    with gzip.open(source,'rb') as inp,open(dest,'wb') as out:
        while True:
            chunk=inp.read(256*1024)
            if not chunk:break
            total+=len(chunk)
            if total>MAX_DB_BYTES:raise ColdRestoreError('MEGA_SQLITE_TOO_LARGE')
            out.write(chunk)
    with closing(sqlite3.connect(dest)) as db:
        if db.execute('PRAGMA quick_check').fetchone()[0]!='ok':
            raise ColdRestoreError('MEGA_SQLITE_CORRUPT')
    return total


TAIL_RE=re.compile(r'^\d{8}T\d{6}Z_seq(\d{12})_[0-9a-f]{8}\.json\.gz$')


def _checkpoint(path):
    # sqlite_sequence is not UNIQUE on name. Some older replays inserted
    # duplicate rows. Never use an arbitrary first row as the durable cursor.
    with closing(sqlite3.connect(path)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='critical_events'").fetchone():return 0
        highest=db.execute('SELECT COALESCE(MAX(id),0) FROM critical_events').fetchone()[0]
        seq=db.execute("SELECT COALESCE(MAX(seq),0) FROM sqlite_sequence WHERE name='critical_events'").fetchone()[0] if db.execute("SELECT 1 FROM sqlite_master WHERE name='sqlite_sequence'").fetchone() else 0
        return max(int(highest),int(seq))


def _fetch_tail(mega,root,chat,module,stage,db_path,snapshot_checkpoint,published):
    """Restore the latest cumulative tail. On a gap, bridge with retained
    immutable archives, not by skipping sequences or changing the base cursor.
    """
    if module not in ('finance','forwarding','ui'):return 0
    prefix=f'{root}/critical_v2/{chat}/{module}'
    active=prefix+'/active'
    archive=prefix+'/archive'
    def candidates(folder):
        return [(int(TAIL_RE.fullmatch(n).group(1)),n,folder) for n in _lsf(mega,folder) if TAIL_RE.fullmatch(n)]
    entries=sorted(candidates(active),reverse=True)
    # Keep the fast path: one active listing + one file. Search archives only
    # if the active directory is empty or its newest file cannot cover the base.
    if not entries:entries=sorted(candidates(archive),reverse=True)
    if entries:
        downloaded={}
        def load(entry):
            if entry in downloaded:return downloaded[entry]
            end,name,folder=entry
            path=stage/f'tail_{len(downloaded):04d}.gz'
            _download(mega,folder+'/'+name,path)
            try:obj=read_envelope(path)
            except (ValueError,OSError,EOFError):raise ColdRestoreError('MEGA_CRITICAL_FILE_INVALID') from None
            if obj.get('kind')!='pereprava_critical_cumulative_v2' or obj.get('module')!=module or obj.get('chat_id')!=int(chat[5:]):
                raise ColdRestoreError('MEGA_CRITICAL_IDENTITY_INVALID')
            base=obj.get('base_seq');through=obj.get('through_seq');events=obj['events']
            if type(base) is not int or type(through) is not int or base<0 or through!=end or through<base or len(events)!=through-base:
                raise ColdRestoreError('MEGA_CRITICAL_CURSOR_INVALID')
            if any(not isinstance(ev,dict) or ev.get('seq')!=base+i for i,ev in enumerate(events,1)):
                raise ColdRestoreError('MEGA_CRITICAL_BOUNDARY_INVALID')
            downloaded[entry]=(path,base,through,obj.get('snapshot',''))
            return downloaded[entry]
        newest=entries[0];path,base,through,stamp=load(newest)
        LOG.info('MEGA recovery cursor chat=%s module=%s snapshot_seq=%d tail_base=%d tail_through=%d tail_snapshot=%s',chat,module,snapshot_checkpoint,base,through,stamp if isinstance(stamp,str) and SNAP_RE.fullmatch(stamp) else 'unknown')
        chosen=[path]
        if base>snapshot_checkpoint:
            pool=sorted(set(entries+candidates(archive)),reverse=True)
            # Start at the latest base and walk backwards through overlapping
            # intervals. No need to fetch every historical revision.
            need=base
            for entry in pool:
                if need<=snapshot_checkpoint:break
                if entry==newest or entry[0]<need:continue
                if len(downloaded)>=128:raise ColdRestoreError('MEGA_CRITICAL_ARCHIVE_SEARCH_LIMIT')
                older,older_base,older_end,_=load(entry)
                if older_base<need<=older_end:
                    chosen.append(older);need=older_base
            if need>snapshot_checkpoint:
                # Old deployments used noncumulative batches. They may bridge
                # the very first interval during a version migration.
                old=f'{root}/critical/{chat}/{module}'
                legacy=sorted(n for n in _lsf(mega,old) if re.fullmatch(r'\d{12}-\d{12}\.json\.gz',n))
                if len(legacy)>3000:raise ColdRestoreError('MEGA_LEGACY_TAIL_TOO_MANY_FILES')
                for i,name in enumerate(legacy):
                    first,last=map(int,name.removesuffix('.json.gz').split('-'))
                    if last<=snapshot_checkpoint or first>need:continue
                    f=stage/f'bridge_old_{i:05d}.gz';_download(mega,old+'/'+name,f)
                    obj=read_envelope(f)
                    if obj.get('chat_id')!=int(chat[5:]) or obj.get('module')!=module:raise ColdRestoreError('MEGA_CRITICAL_IDENTITY_INVALID')
                    chosen.append(f)
                if len(chosen)==1:raise ColdRestoreError('MEGA_CRITICAL_SNAPSHOT_GAP')
            LOG.info('MEGA critical gap bridge chat=%s module=%s files=%d',chat,module,len(chosen))
        try:applied=replay_one(db_path,module,chosen)
        except (ValueError,sqlite3.Error) as e:
            reason=str(e) if isinstance(e,CriticalReplayError) else getattr(e,'sqlite_errorname',type(e).__name__)
            LOG.warning('MEGA strict critical replay rejected chat=%s module=%s reason=%s',chat,module,reason)
            raise ColdRestoreError('MEGA_CRITICAL_SNAPSHOT_GAP' if isinstance(e,CriticalReplayError) and e.code=='MISSING_SEQUENCE' else 'MEGA_CRITICAL_REPLAY_INVALID') from None
        if _checkpoint(db_path)<max(snapshot_checkpoint,through):raise ColdRestoreError('MEGA_CRITICAL_SNAPSHOT_GAP')
        published[(chat,module)]=max(snapshot_checkpoint,through)
        return applied
    old=f'{root}/critical/{chat}/{module}'
    names=[name for name in _lsf(mega,old) if re.fullmatch(r'\d{12}-\d{12}\.json\.gz',name)]
    if not names:return 0
    if len(names)>3000:raise ColdRestoreError('MEGA_LEGACY_TAIL_TOO_MANY_FILES')
    local=[]
    for i,name in enumerate(sorted(names)):
        path=stage/f'old_{i:05d}.json.gz'
        _download(mega,old+'/'+name,path)
        obj=read_envelope(path)
        if obj.get('chat_id')!=int(chat[5:]) or obj.get('module')!=module:raise ColdRestoreError('MEGA_CRITICAL_IDENTITY_INVALID')
        local.append(path)
    return replay_one(db_path,module,local)


def _module_bases(mega,root):
    """Committed independent bases; interrupted uploads have no manifest."""
    result={};base=root+'/module_bases_v1'
    chats=[c for c in _lsf(mega,base,directories=True) if CHAT_RE.fullmatch(c)]
    if len(chats)>1500:raise ColdRestoreError('MEGA_MODULE_BASE_LIMIT')
    for chat in chats:
        for module in _lsf(mega,base+'/'+chat,directories=True):
            if module not in ALLOWED:continue
            parent=f'{base}/{chat}/{module}'
            stamps=[x for x in _lsf(mega,parent,directories=True) if SNAP_RE.fullmatch(x)]
            if len(stamps)>100:raise ColdRestoreError('MEGA_MODULE_BASE_LIMIT')
            for stamp in stamps:
                remote=parent+'/'+stamp
                if 'manifest.json' not in _lsf(mega,remote):continue
                items=_safe_items_from_manifest(_read_json(mega,remote+'/manifest.json'),stamp)
                if len(items)!=1 or items[0]['path']!=f'{chat}/{module}.sqlite3.gz':raise ColdRestoreError('MEGA_MODULE_BASE_IDENTITY')
                item=items[0];key=(chat,module)
                if key not in result or (item['checkpoint'],stamp)>(result[key][0]['checkpoint'],result[key][1]):
                    result[key]=(item,stamp,remote)
    return result


def _install_module_bases(mega,bases,stage,dl,checkpoints):
    for i,(key,(item,stamp,remote)) in enumerate(bases.items()):
        if key in checkpoints and checkpoints[key]>=item['checkpoint']:continue
        local=dl/f'module_{i}.gz';_download(mega,remote+'/'+item['path'],local)
        if local.stat().st_size!=item['size']:raise ColdRestoreError('MEGA_MODULE_BASE_SIZE')
        with local.open('rb') as fp:
            h=hashlib.sha256()
            for chunk in iter(lambda:fp.read(256*1024),b''):h.update(chunk)
        if h.hexdigest()!=item['sha256']:raise ColdRestoreError('MEGA_MODULE_BASE_HASH')
        chat,module=key;dest=stage/chat/(module+'.sqlite3');dest.parent.mkdir(parents=True,exist_ok=True)
        _inflate(local,dest)
        if _checkpoint(dest)!=item['checkpoint']:raise ColdRestoreError('MEGA_MODULE_BASE_CURSOR')
        checkpoints[key]=item['checkpoint']


def restore_from_mega(mega):
    """Recover latest complete base + cumulative deltas, with one base transfer.

    No working SQLite files are touched until staging, checksum verification and
    strict journal replay have all completed successfully. Snapshot listings
    include active and archived bases; each selected snapshot uses one bulk download.
    """
    data=mega.data_dir.resolve()
    existing={p.relative_to(data).as_posix():p for p in data.glob('chat_*/*.sqlite3') if p.stem in ALLOWED}
    root=f'finance24:{mega.remote_dir}/finance_2_6'
    # Compare active and archive timestamps before selecting the latest base.
    stamps=sorted([(s,source) for source in (root,root+'/archive')
                   for s in _lsf(mega,source,directories=True) if SNAP_RE.fullmatch(s)],
                  key=lambda item:(item[0],item[1]==root),reverse=True)
    bases=_module_bases(mega,root)
    if not stamps:
        if bases:raise ColdRestoreError('MEGA_MODULE_BASE_WITHOUT_GLOBAL_SNAPSHOT')
        if getattr(mega,'_require_existing_snapshot',False):
            raise ColdRestoreError('MEGA_FALLBACK_NO_EXISTING_SNAPSHOT')
        if any(_lsf(mega,root+'/'+kind,directories=True) for kind in ('critical_v2','critical')):
            raise ColdRestoreError('MEGA_CRITICAL_WITHOUT_SNAPSHOT')
        LOG.info('No MEGA snapshot folders; starting a new database after successful remote listing')
        return {'fresh':not bool(existing),'local_preserved':bool(existing),'count':0}
    parent=data.parent
    parent.mkdir(parents=True,exist_ok=True)
    last_error=None
    required_paths=set();required_checkpoints={}
    for stamp,source_root in stamps[:24]:
        with tempfile.TemporaryDirectory(prefix='mega_recovery_download_') as tmp:
            dl=Path(tmp);full=dl/'full'
            try:
                _run(mega,['--transfers=2','--checkers=2','--retries=1',
                           'copy',f'{source_root}/{stamp}',str(full)])
                marker=full/'manifest.json'
                verified=marker.is_file()
                if verified:
                    try:obj=json.loads(marker.read_text('utf-8'))
                    except (UnicodeError,ValueError):raise ColdRestoreError('MEGA_MANIFEST_INVALID') from None
                    items=_safe_items_from_manifest(obj,stamp)
                else:
                    # Pre-2.7.5 folders have no commit marker. The previous
                    # application did not record what a complete set contains.
                    # Every present database is validated, but completeness
                    # of old unmarked folder cannot be certified.
                    items=[]
                    for path in full.glob('chat_*/*.sqlite3.gz'):
                        rel=path.relative_to(full).as_posix()
                        if not re.fullmatch(r'chat_-?\d+/(finance|forwarding|ui)\.sqlite3\.gz',rel):continue
                        items.append({'path':rel,'size':path.stat().st_size,
                                      'sha256':'','checkpoint':0})
                    if not items:raise ColdRestoreError('MEGA_LEGACY_SNAPSHOT_EMPTY')
                    LOG.warning('Legacy snapshot without manifest: verifying each available DB')
                candidate_paths={item['path'] for item in items}|{x[0]['path'] for x in bases.values()}
                if not required_paths.issubset(candidate_paths):raise ColdRestoreError('MEGA_OLDER_SNAPSHOT_MISSING_MODULE')
                required_paths.update(candidate_paths)
                if verified:
                    for item in items:
                        key=(item['path'].split('/')[0],item['path'].split('/')[1].removesuffix('.sqlite3.gz'))
                        required_checkpoints[key]=max(required_checkpoints.get(key,0),item['checkpoint'])
                stage=Path(tempfile.mkdtemp(prefix='.mega_recovery_',dir=str(parent)))
                try:
                    counts={};checkpoints={};published={}
                    for item in items:
                        rel=item['path'];chat,module=rel.split('/')
                        module=module.removesuffix('.sqlite3.gz')
                        dest=stage/chat/(module+'.sqlite3');dest.parent.mkdir(parents=True,exist_ok=True)
                        local=full/rel
                        if not local.is_file():raise ColdRestoreError('MEGA_SNAPSHOT_MISSING_FILE')
                        if local.stat().st_size!=item['size']:
                            raise ColdRestoreError('MEGA_SNAPSHOT_SIZE_MISMATCH')
                        if verified:
                            h=hashlib.sha256()
                            with local.open('rb') as fp:
                                for part in iter(lambda:fp.read(256*1024),b''):h.update(part)
                            if h.hexdigest()!=item['sha256']:
                                raise ColdRestoreError('MEGA_SNAPSHOT_CHECKSUM_MISMATCH')
                        _inflate(local,dest)
                        if module in ('finance','forwarding','ui'):
                            cursor=_checkpoint(dest)
                            if verified and cursor!=item['checkpoint']:
                                LOG.error('MEGA snapshot checkpoint mismatch chat=%s module=%s manifest=%d sqlite=%d',chat,module,item['checkpoint'],cursor)
                                raise ColdRestoreError('MEGA_SNAPSHOT_CHECKPOINT_MISMATCH')
                            checkpoints[(chat,module)]=cursor
                            required_checkpoints[(chat,module)]=max(required_checkpoints.get((chat,module),0),cursor)
                    _install_module_bases(mega,bases,stage,dl,checkpoints)
                    # A tail must never disappear merely because its module was not in the manifest.
                    for kind in ('critical_v2','critical'):
                        folder=root+'/'+kind
                        for chat in _lsf(mega,folder,directories=True):
                            if not CHAT_RE.fullmatch(chat):continue
                            for module in _lsf(mega,folder+'/'+chat,directories=True):
                                if module in ALLOWED and (chat,module) not in checkpoints:
                                    raise ColdRestoreError('MEGA_CRITICAL_MODULE_WITHOUT_BASE')
                    for index,((chat,module),checkpoint) in enumerate(checkpoints.items()):
                        taildir=dl/f'tails_{index}';taildir.mkdir()
                        dest=stage/chat/(module+'.sqlite3')
                        counts[(chat,module)]=_fetch_tail(mega,root,chat,module,taildir,dest,checkpoint,published)
                        if _checkpoint(dest)<required_checkpoints.get((chat,module),0):
                            raise ColdRestoreError('MEGA_OLDER_SNAPSHOT_BELOW_HIGHWATER')
                    # Validate surviving files first. Never replace an existing
                    # working database with a remote file, even if it is older.
                    for rel,local_path in existing.items():
                        with closing(sqlite3.connect(f'file:{local_path}?mode=ro',uri=True)) as db:
                            if db.execute('PRAGMA quick_check').fetchone()[0]!='ok':raise ColdRestoreError('MEGA_LOCAL_SQLITE_CORRUPT')
                        remote_path=stage/rel
                        if remote_path.is_file() and _checkpoint(local_path)<_checkpoint(remote_path):
                            raise ColdRestoreError('MEGA_LOCAL_BELOW_REMOTE_CURSOR')
                    missing=[p for p in stage.glob('chat_*/*.sqlite3') if p.relative_to(stage).as_posix() not in existing]
                    for p in missing:
                        dest=data/p.relative_to(stage)
                        if any(Path(str(dest)+suffix).exists() for suffix in ('-wal','-shm','-journal')):
                            raise ColdRestoreError('MEGA_ORPHAN_SQLITE_SIDECAR')
                    # Clear UI input state even for an old snapshot without tails.
                    for p in missing:
                        if p.stem in ('finance','ui'):
                            # Replay already validated/rebuilt a module when a tail was present.
                            if not counts.get((p.parent.name,p.stem)):replay_one(p,p.stem,[])
                    if not data.exists() or not any(data.iterdir()):
                        if data.exists():data.rmdir()
                        stage.rename(data)
                    else:
                        # Atomic no-overwrite publish of each validated missing module.
                        for p in missing:
                            dest=data/p.relative_to(stage);dest.parent.mkdir(parents=True,exist_ok=True)
                            os.link(p,dest)
                            p.unlink()

                    try:
                        when=datetime.strptime(stamp[:16],'%Y%m%dT%H%M%SZ').replace(tzinfo=timezone.utc).timestamp()
                        age=max(0,__import__('time').time()-when)
                        mega.last_success=__import__('time').monotonic()-age
                        mega.last_full_uploaded=when
                    except (ValueError,OverflowError):pass
                    # Restoring an archived base requires a fresh root commit.
                    mega._active_stamp=stamp if verified and source_root==root else ''
                    mega._snapshot_checkpoints=checkpoints if mega._active_stamp else {}
                    mega._module_checkpoints={k:v[0]['checkpoint'] for k,v in bases.items()}
                    mega._published_seq.update(published)
                    LOG.info('MEGA cold restore complete stamp=%s verified=%s databases=%d replayed=%d',
                             stamp,verified,len(checkpoints),sum(counts.values()))
                    return {'fresh':False,'stamp':stamp,'verified':verified,
                            'count':len(missing),'local_preserved':bool(existing),'critical_applied':sum(counts.values())}
                finally:
                    if stage.exists():shutil.rmtree(stage,ignore_errors=True)
            except (ValueError,sqlite3.Error,EOFError,gzip.BadGzipFile) as e:
                last_error=ColdRestoreError('MEGA_SNAPSHOT_OR_JOURNAL_INVALID')
                LOG.error('MEGA snapshot %s invalid (%s); checking older base',stamp,type(e).__name__)
            except ColdRestoreError as e:
                if str(e).startswith(('MEGA_RESTORE_AUTH','MEGA_RESTORE_NETWORK',
                                      'MEGA_RESTORE_RATE','MEGA_RESTORE_TIMEOUT')):
                    raise
                if str(e) in ('MEGA_RESTORE_LOCAL_DATA_NOT_EMPTY','MEGA_RESTORE_MEGACMD_LIST_FORMAT','MEGA_LOCAL_SQLITE_CORRUPT','MEGA_LOCAL_BELOW_REMOTE_CURSOR','MEGA_ORPHAN_SQLITE_SIDECAR'):raise
                last_error=e
                LOG.error('MEGA snapshot %s unavailable (%s); checking older base',stamp,e)
    raise ColdRestoreError('MEGA_NO_RECOVERABLE_SNAPSHOT') from last_error
