"""Critical recovery scheduler: deadline, backpressure, incremental follow-up."""
import tempfile,threading,time,unittest
from pathlib import Path
from unittest.mock import patch
from mega_backup import MegaSnapshots,MegaUploadError
from storage import Storage
from finance_parser import Transaction

class FastCritical(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name);self.store=Storage(self.root)
        self.m=MegaSnapshots(self.root,environ={'MEGA_ENABLED':'1','MEGA_BACKUP_DIR_mini':'safe','MINI_CRITICAL_POLL_SECONDS':'15'})
        self.m._rclone_env={};self.m._archive_previous_snapshots=lambda stamp:None
    def add(self,key,cid=101):
        self.store.add_transaction(cid,key,'2026-12-19',Transaction(-100,'ARS','test',False),1)
    def test_retry_timing_and_catchup_while_upload_running(self):
        self.add('base');m=self.m;m._upload=lambda cmd:None;m.snapshot()
        attempts=[];done=threading.Event()
        def upload(cmd):
            if '/critical_v2/' not in str(cmd[-1]):return
            attempts.append(time.monotonic())
            if len(attempts)==1:raise MegaUploadError('NETWORK_OR_TIMEOUT')
            if len(attempts)==2:
                # The worker has already frozen its batch; signal arrives
                # while its running flag is set. A new batch must follow.
                self.add('during');m.mark_dirty(101)
                time.sleep(.08)
            if len(attempts)==3:done.set()
        m._upload=upload;self.add('next')
        with patch('mega_backup.capacity_available',return_value=True),self.assertLogs('finance26.mega',level='INFO') as logs:
            worker=threading.Thread(target=m._critical_loop,daemon=True);worker.start()
            try:
                m.mark_dirty(101)
                self.assertTrue(done.wait(6),'retry/follow-up did not happen before 15s idle poll')
                limit=time.monotonic()+2
                while time.monotonic()<limit and (m._critical_running or not m.last_critical_detail or m.last_critical_detail['through_seq']<3):time.sleep(.02)
                self.assertEqual(len(attempts),3)
                self.assertLess(attempts[1]-attempts[0],4)
                self.assertGreaterEqual(attempts[1]-attempts[0],.85)
                self.assertLess(attempts[2]-attempts[1],3)
                self.assertEqual(m._critical_retry,{})
                self.assertEqual(m.last_critical_detail['module'],'finance')
                self.assertGreaterEqual(m.last_critical_detail['through_seq'],3)
                self.assertEqual(m.critical_status()['pending'],0)
                self.assertIn('category=NETWORK_OR_TIMEOUT','\n'.join(logs.output))
                self.assertIn('retry_in_s=1','\n'.join(logs.output))
                self.assertIn('oldest_age_ms_est=','\n'.join(logs.output))
            finally:m.stop.set();m.critical_wake.set();worker.join(2)
    def test_backoff_and_pressure_do_not_spin(self):
        m=self.m
        self.assertEqual(m.critical_poll,15)
        self.assertEqual([m._critical_retry_seconds(i,'NETWORK_OR_TIMEOUT') for i in range(1,8)],[1,2,4,8,16,32,60])
        self.assertEqual(m._critical_retry_seconds(1,'RATE_LIMIT_OR_QUOTA'),30)
        self.assertEqual(m._critical_retry_seconds(6,'AUTH_OR_PERMISSIONS'),300)
        path=self.root/'chat_101'/'finance.sqlite3'
        m._critical_retry[path]=(1,1001)
        self.assertEqual(m._critical_wait_seconds(1000),1)
        self.assertEqual(m._critical_wait_seconds(1005),1)
        self.assertEqual(m._critical_error(MegaUploadError('https://secret@host/password')),'MEGA_UPLOAD_ERROR')
    def test_full_snapshot_covering_failed_batch_clears_retry(self):
        m=self.m;self.add('base');m._upload=lambda cmd:None;m.snapshot()
        self.add('after');source=self.root/'chat_101'/'finance.sqlite3'
        m._critical_retry[source]=(1,0);m._critical_errors[source]='NETWORK_OR_TIMEOUT'
        m.snapshot()  # A confirmed full base already contains this row.
        with patch('mega_backup.capacity_available',return_value=True),patch('mega_backup.threading.Thread') as thread:
            m.flush_critical_once(background=True);thread.assert_not_called()
        self.assertNotIn(source,m._critical_retry)
        self.assertNotIn(source,m._critical_errors)
        self.assertEqual(m.critical_status()['pending'],0)
    def test_finance_priority_hint_and_bounded_workers(self):
        m=self.m;m._active_stamp='base'
        for cid in (101,102,103,104,105):
            self.add(str(cid),cid)
            m._snapshot_checkpoints[(f'chat_{cid}','finance')]=0
        m.mark_dirty(105)
        with patch('mega_backup.capacity_available',return_value=True),patch('mega_backup.threading.Thread') as thread:
            m.flush_critical_once(background=True)
            self.assertEqual(thread.call_count,3)
            self.assertIn('chat_105',thread.call_args_list[0].kwargs['name'])
            m.flush_critical_once(background=True)
            self.assertEqual(thread.call_count,3)
        self.assertEqual(len(m._critical_running),3)

if __name__=='__main__':unittest.main()
