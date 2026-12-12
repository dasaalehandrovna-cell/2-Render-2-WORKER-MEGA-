import os, tempfile, time, unittest, subprocess, shutil, json
from pathlib import Path
from unittest.mock import patch
import mini_recovery as m
from finance_parser import Transaction
from storage import Storage
from mega_backup import MegaSnapshots
from forwarding_sql import ForwardStore
import google_sheets as gs

class MiniRecovery(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);self.cloud=self.root/'cloud';self.cloud.mkdir()
        self.local=self.root/'local';self.src=self.root/'source';self.cid=12345
        self.env={'MEGA_ENABLED':'1','MEGA_BACKUP_DIR_MINI_1':'original','MEGA_EMAIL':'test','MEGA_PASSWORD':'test','RCLONE_BIN':str(Path(__file__).with_name('fake_rclone_275.py').resolve())}
        self.remote_env=dict(os.environ,FAKE_MEGA_ROOT=str(self.cloud))
        patcher=patch.object(MegaSnapshots,'_run_rclone',self.fake_run)
        patcher.start();self.addCleanup(patcher.stop)
    def fake_run(self, cmd, **kwargs):
        def convert(p):return self.cloud/p.split(':',1)[1].lstrip('/') if p.startswith('finance24:') else Path(p)
        op=next(i for i,x in enumerate(cmd) if x in ('copyto','moveto','lsf','cat','lsjson','copy','mkdir','deletefile'))
        kind=cmd[op];out=b''
        if kind in ('copyto','moveto','copy'):
            src,dst=map(convert,cmd[op+1:op+3]);dst.parent.mkdir(parents=True,exist_ok=True)
            if kind=='copy':shutil.copytree(src,dst,dirs_exist_ok=True)
            elif kind=='moveto':shutil.move(src,dst)
            else:shutil.copyfile(src,dst)
        elif kind=='cat':out=convert(cmd[op+1]).read_bytes()
        elif kind=='mkdir':convert(cmd[-1]).mkdir(parents=True,exist_ok=True)
        elif kind=='deletefile':convert(cmd[-1]).unlink()
        elif kind=='lsf':
            p=convert(cmd[-1]);out=(''.join(q.name+('/' if q.is_dir() else '')+'\n' for q in sorted(p.iterdir()) if q.is_dir()==('--dirs-only' in cmd)) if p.exists() else '').encode()
        elif kind=='lsjson':
            p=convert(cmd[-1]);out=json.dumps([{'Path':q.relative_to(p).as_posix(),'Size':q.stat().st_size if q.is_file() else 0,'IsDir':q.is_dir()} for q in p.rglob('*')] if p.exists() else []).encode()
        return subprocess.CompletedProcess(cmd,0,out,b'')
    def setup(self,worker):
        worker._rclone_env=self.remote_env;return True
    def seed(self):
        store=Storage(self.src);store.add_transaction(self.cid,'test','2026-12-01',Transaction(100,'ARS','source',False),1)
        fwd=ForwardStore(self.src,self.cid);fwd.set_setting(self.cid,'google_spreadsheet_id','abcdefgh1234567890abcd')
        mega=MegaSnapshots(self.src,environ=self.env);self.setup(mega);mega.snapshot()
    def hashes(self,path):
        import hashlib
        return {str(p.relative_to(path)):hashlib.sha256(p.read_bytes()).hexdigest() for p in path.rglob('*') if p.is_file()}
    def test_initial_source_copy_and_own_precedence(self):
        self.seed();before=self.hashes(self.cloud/'original')
        mini=m.new_mega(self.local,self.env)
        def recover(obj):
            with patch.object(MegaSnapshots,'_setup',lambda worker:self.setup(worker)),patch.object(MegaSnapshots,'start',return_value=True):
                return m.recover(obj,timeout=15)
        r=recover(mini);self.assertEqual(r['state'],'ready');self.assertTrue(r['seeded']);self.assertEqual(mini.remote_dir,m.OWN_DIR)
        self.assertEqual(Storage(self.local).transaction_by_key(self.cid,'test')['amount_minor'],100)
        self.assertEqual(ForwardStore(self.local,self.cid).get_setting(self.cid,'google_spreadsheet_id',''),'')
        mini.snapshot();self.assertTrue((self.cloud/m.OWN_DIR).exists());self.assertEqual(before,self.hashes(self.cloud/'original'))
        import shutil;shutil.rmtree(self.local)
        next_mini=m.new_mega(self.local,self.env);r=recover(next_mini)
        self.assertEqual(r['state'],'ready');self.assertFalse(r['seeded']);self.assertEqual(Storage(self.local).transaction_by_key(self.cid,'test')['amount_minor'],100)
    def test_no_remote_overwrite_on_network_error(self):
        mini=m.new_mega(self.local,self.env)
        with patch.object(MegaSnapshots,'_setup',lambda worker:self.setup(worker)),patch('mini_recovery.restore_from_mega',side_effect=RuntimeError('network')),patch.object(MegaSnapshots,'start') as start:
            r=m.recover(mini,timeout=2)
        self.assertEqual(r['state'],'degraded');start.assert_not_called();self.assertFalse(m.local_files(self.local))
    def test_timeout_cannot_publish_late_database(self):
        mini=m.new_mega(self.local,self.env)
        def late(worker):
            time.sleep(.1);Storage(worker.data_dir).add_transaction(self.cid,'late','2026-12-01',Transaction(100,'ARS','late',False),1);return {'fresh':False,'count':1}
        with patch.object(MegaSnapshots,'_setup',lambda worker:self.setup(worker)),patch('mini_recovery.restore_from_mega',side_effect=late):
            r=m.recover(mini,timeout=.01);time.sleep(.25)
        self.assertEqual(r['reason'],'MEGA_BOOT_TIMEOUT');self.assertFalse(m.local_files(self.local))
    def test_source_folder_collision(self):
        for name in (m.OWN_DIR,m.OWN_DIR+'/nested','../parent','/','a//b'):
            if name=='/':continue
            with self.assertRaises(ValueError):m.main_folder({'MEGA_BACKUP_DIR_MAIN':name})
    def test_hardcoded_sheet(self):
        with patch.dict(os.environ,{'GOOGLE_SHEETS_SPREADSHEET_ID':'old','GOOGLE_SHEETS_MODE2_SPREADSHEET_ID':'old2'}):
            self.assertEqual(gs.owner_target(),gs.MINI_APP_SPREADSHEET_ID);self.assertEqual(gs.owner_target(2),gs.MINI_APP_SPREADSHEET_ID)
