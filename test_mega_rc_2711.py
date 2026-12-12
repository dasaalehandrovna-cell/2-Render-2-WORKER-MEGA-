import http.client
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from finance_parser import Transaction
from mega_backup import MegaSnapshots,MegaUploadError
from mega_restore_v275 import restore_from_mega
from storage import Storage
from forwarding_sql import ForwardStore

class RCIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);self.local=self.root/'db';self.cid=123456
        self.env={'MEGA_ENABLED':'1','MEGA_BACKUP_DIR_mini':'test-folder','MEGA_EMAIL':'test@example.invalid',
                  'MEGA_PASSWORD':'dummy','HOME':str(self.root),'PATH':os.environ['PATH'],
                  'RCLONE_BIN':str(Path(__file__).with_name('fake_rcd_2711.py'))}
        self.mega=self.new_mega()
    def new_mega(self):
        mega=MegaSnapshots(self.local,environ=self.env);self.assertTrue(mega._setup());self.addCleanup(mega._rc.close);return mega
    def event(self,key,amount):
        return Storage(self.local).add_transaction(self.cid,key,'2026-11-24',Transaction(amount,'ARS',key,False),1)
    def test_rc_snapshot_tail_cold_restore_and_download(self):
        self.event('before',-300);Storage(self.local).panel(self.cid)
        ForwardStore(self.local,self.cid).set_route(self.cid,9876,'normal',True)
        self.assertEqual(self.mega.snapshot(),3)
        self.event('after',25);self.event('zero',0)
        self.assertEqual(self.mega.flush_critical_once(),2)
        stamp=self.mega._active_stamp
        self.mega.browser_dir=f'finance_2_6/{stamp}/chat_{self.cid}'
        items=self.mega.list_remote_files(force=True)
        item=next(x for x in items if x['path'].endswith('/finance.sqlite3.gz'))
        target=self.root/'download.gz';self.mega.download_remote_file(item,target)
        self.assertEqual(target.stat().st_size,item['size'])
        self.assertEqual(self.mega._rc.starts,1)
        # restart simulates lost Render disk; new daemon and same remote folder
        self.mega._rc.close();shutil.rmtree(self.local)
        neo=self.new_mega();result=restore_from_mega(neo)
        self.assertTrue(result['verified']);self.assertEqual(result['critical_applied'],2)
        self.assertEqual([Storage(self.local).transaction_by_key(self.cid,k)['amount_minor'] for k in ('before','after','zero')],[-300,25,0])
        self.assertTrue(ForwardStore(self.local,self.cid).get_route(self.cid,9876)['normal_enabled'])
        self.assertEqual(neo._rc.starts,1)
    def test_daemon_reused_and_restarted_after_exit(self):
        rc=self.mega._rc
        session=rc.ensure_started();self.assertIs(rc.ensure_started()[0],session[0])
        # unauthenticated loopback access is rejected
        conn=http.client.HTTPConnection('127.0.0.1',session[1],timeout=2)
        conn.request('POST','/core/version','{}');self.assertEqual(conn.getresponse().status,401);conn.close()
        session[0].kill();session[0].wait(timeout=2)
        self.assertTrue(rc.call('core/version',{},2)['version']);self.assertEqual(rc.starts,2)
    def test_parallel_upload_and_error_no_false_success(self):
        src=self.root/'data';src.write_bytes(b'abc');base='finance24:test-folder/'
        def upload(name):self.mega._upload([self.mega.rclone,'copyto',str(src),base+name])
        with ThreadPoolExecutor(max_workers=3) as pool:list(pool.map(upload,['one','two','three']))
        self.assertEqual(self.mega._rc.starts,1)
        with self.assertRaisesRegex(MegaUploadError,'RATE_LIMIT_OR_QUOTA'):upload('fail-upload')
        self.assertFalse((self.root/'fake_cloud/test-folder/fail-upload').exists())
        with self.assertRaises(subprocess.TimeoutExpired):self.mega._rc.run([self.mega.rclone,'copyto',str(src),base+'slow-upload'],timeout=.25)
    def test_archive_file_and_directory(self):
        self.event('first',1);self.mega.snapshot();first=self.mega._active_stamp
        # Snapshot names order by UTC second, not the random suffix.
        # Simulate the next scheduled period without a real sleep.
        from datetime import datetime,timedelta,timezone
        from unittest.mock import patch
        with patch('mega_backup.datetime') as clock:
            clock.now.return_value=datetime.now(timezone.utc)+timedelta(seconds=2)
            self.event('second',2);self.mega.snapshot()
        root=self.root/'fake_cloud/test-folder/finance_2_6'
        self.assertTrue((root/'archive'/first/'manifest.json').exists())
        self.assertFalse((root/first).exists())
        src=self.root/'temp.gz';src.write_bytes(b'abc')
        self.mega._upload([self.mega.rclone,'copyto',str(src),'finance24:test-folder/active/a.gz'])
        self.mega._upload([self.mega.rclone,'moveto','finance24:test-folder/active/a.gz','finance24:test-folder/archive/a.gz'])
        self.assertEqual((self.root/'fake_cloud/test-folder/archive/a.gz').read_bytes(),b'abc')
    def test_cli_explicit(self):
        other=MegaSnapshots(self.local,environ=dict(self.env,MEGA_TRANSPORT='cli'))
        self.assertTrue(other._setup());self.assertIsNone(other._rc)
        self.assertEqual(other.transport,'cli')
