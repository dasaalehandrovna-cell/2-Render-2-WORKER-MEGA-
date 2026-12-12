import tempfile,unittest
from pathlib import Path
from unittest.mock import patch
from mega_backup import MegaSnapshots
from storage import Storage
from finance_parser import Transaction
import forwarding_sql as fw
from test_mega275 import BatchForwardTests

class WorkerTests(unittest.TestCase):
    def test_independent_workers_and_idle_cursor(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);s=Storage(root)
            for cid in (101,102):s.add_transaction(cid,'a','2026-11-25',Transaction(100,'ARS','a',False),1)
            m=MegaSnapshots(root,environ={'MEGA_ENABLED':'1','MEGA_BACKUP_DIR_mini':'scope'});m._rclone_env={};m._active_stamp='base'
            m._snapshot_checkpoints={(f'chat_{cid}','finance'):0 for cid in (101,102)}
            with patch('mega_backup.capacity_available',return_value=True),patch('mega_backup.threading.Thread') as thread,patch.object(m,'_flush_critical_one',return_value=1):
                m.flush_critical_once(background=True)
                self.assertEqual(thread.call_count,2)
                m.flush_critical_once(background=True);self.assertEqual(thread.call_count,2)
                for call in thread.call_args_list:call.kwargs['target']()
                self.assertFalse(m._critical_running)
                m._published_seq={(f'chat_{cid}','finance'):100 for cid in (101,102)}
                m.flush_critical_once(background=True);self.assertEqual(thread.call_count,2)
    def test_pressure_preserves_work_without_launch(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);s=Storage(root);s.add_transaction(101,'a','2026-11-25',Transaction(100,'ARS','a',False),1)
            m=MegaSnapshots(root,environ={'MEGA_ENABLED':'1','MEGA_BACKUP_DIR_mini':'scope'});m._rclone_env={};m._active_stamp='base'
            with patch('mega_backup.capacity_available',return_value=False),patch('mega_backup.threading.Thread') as thread:
                m.flush_critical_once(background=True);thread.assert_not_called()
            self.assertFalse(m._critical_running)

class DirectForward(BatchForwardTests):
    def test_pressure_does_not_ack_unstarted_forward(self):
        with patch.object(fw,'capacity_available',return_value=False):
            with self.assertRaisesRegex(RuntimeError,'resource pressure'):
                self.engine.schedule({'chat':{'id':-10011},'message_id':999,'text':'test'})
        self.assertFalse(self.tg.calls)
