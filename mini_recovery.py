"""Mini App cloud isolation and bounded, staged cold restore.
The ordinary bot folder is read-only; unknown cloud status never authorizes writes.
"""
import os
import queue
import re
import sqlite3
import tempfile
import threading
from contextlib import closing
from pathlib import Path
from mega_backup import MegaSnapshots
from mega_restore_v275 import restore_from_mega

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
        try:timeout=max(1,min(120,int(os.environ.get('MINI_APP_BOOT_TIMEOUT','30'))))
        except ValueError:timeout=30
    results=queue.Queue(maxsize=1)
    decision=threading.Event();accepted=threading.Event()
    existing=bool(local_files(root))
    def work():
        with tempfile.TemporaryDirectory(prefix='mini_app_seed_',dir=root.parent) as tmp:
            stage=Path(tmp)/'stage';stage.mkdir()
            worker=new_mega(stage, mega.env)
            worker.mini_source_env=dict(getattr(mega,'mini_source_env',{}))
            try:
                result=_stage_recovery(worker,root,stage,existing)
                results.put((result,worker,stage))
                decision.wait()
                if accepted.is_set():return
            except Exception as e:
                results.put(({'state':'degraded','reason':type(e).__name__},None,None))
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
        # No normal requests have been admitted yet; never overwrite local modules.
        pending=[(p,root/p.relative_to(stage)) for p in local_files(stage) if not (root/p.relative_to(stage)).exists()]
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
        return dict(result,state='ready',reason='')
    finally:decision.set()
