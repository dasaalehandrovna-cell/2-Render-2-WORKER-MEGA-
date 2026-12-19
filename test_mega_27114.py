"""Prioritized MEGA acknowledgements without changing the recovery envelope."""
import sqlite3,tempfile,time,unittest
from pathlib import Path
from unittest.mock import Mock,patch
from contextlib import closing
from finance_parser import Transaction
from storage import Storage
from forwarding_sql import ForwardStore
from mega_backup import MegaSnapshots
from mega_rc import RcloneRC

class CriticalPriority(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory();self.addCleanup(t.cleanup)
        self.root=Path(t.name)
        self.s=Storage(self.root)
        self.m=MegaSnapshots(self.root,environ={'MEGA_ENABLED':'1','MEGA_BACKUP_DIR_mini':'safe'})
        self.m._rclone_env={};self.m._active_stamp='base'

    def add(self,cid,key):
        return self.s.add_transaction(cid,key,'2026-12-19',Transaction(100,'ARS','test',False),1)

    def test_finance_commit_signal_and_ms_timestamp(self):
        notify=Mock();self.s.on_critical_commit=notify
        self.s.scope_resolver=lambda cid:101
        self.add(100,'one')
        notify.assert_called_once_with(101,'finance')
        self.add(100,'one')
        self.assertEqual(notify.call_count,1)
        with closing(self.s.connect(100)) as db:
            t=db.execute('SELECT recorded_at FROM critical_events ORDER BY id DESC LIMIT 1').fetchone()[0]
            self.assertRegex(t,r'\d{2}:\d{2}:\d{2}\.\d{3}$')
            db.execute('BEGIN IMMEDIATE');db.execute("UPDATE ledger SET note='rollback'")
            self.assertEqual(notify.call_count,1)
            db.execute('ROLLBACK')
        self.assertEqual(notify.call_count,1)
        with closing(self.s.connect(100)) as db:
            db.execute('BEGIN IMMEDIATE');db.execute("UPDATE ledger SET note='changed'")
            self.assertEqual(notify.call_count,1)
            db.commit()
        self.assertEqual(notify.call_count,2)

    def test_old_trigger_migrates_without_touching_event_rows(self):
        self.add(101,'first');path=self.root/'chat_101'/'finance.sqlite3'
        with sqlite3.connect(path) as db:
            trigger=db.execute("SELECT sql FROM sqlite_master WHERE name='crit_ledger_ai'").fetchone()[0]
            old=trigger.replace(',recorded_at)',')').replace(",strftime('%Y-%m-%d %H:%M:%f','now')",'')
            db.execute('DROP TRIGGER crit_ledger_ai');db.execute(old)
            db.execute("UPDATE critical_events SET recorded_at='2026-12-19 00:00:00'")
        self.s._ready.clear();self.add(101,'second')
        with sqlite3.connect(path) as db:
            ts=[r[0] for r in db.execute("SELECT recorded_at FROM critical_events WHERE table_name='ledger' ORDER BY id")]
        self.assertEqual(ts[0],'2026-12-19 00:00:00')
        self.assertRegex(ts[-1],r'\.\d{3}$')

    def test_reserved_slot_and_ui_limit(self):
        m=self.m
        for cid in (101,102,103):
            ForwardStore(self.root,cid).set_route(cid,9876,'normal',True)
            self.s.panel(cid);self.s.update_panel(cid,operation_bold=1)
            for mod in ('forwarding','ui'):
                m._snapshot_checkpoints[(f'chat_{cid}',mod)]=0
        with patch('mega_backup.capacity_available',return_value=True),patch('mega_backup.threading.Thread') as th:
            m.flush_critical_once(background=True)
            self.assertEqual(th.call_count,2)
            self.assertEqual(sum(p.stem=='ui' for p in m._critical_running),0)
            self.add(104,'finance');m._snapshot_checkpoints[('chat_104','finance')]=0;m.mark_dirty(104)
            m.flush_critical_once(background=True)
            self.assertEqual(th.call_count,3)
            self.assertIn('chat_104-finance',th.call_args.kwargs['name'])
            # Under a fair pass, at most one UI may be active.
            m._critical_running.clear();m._critical_priority_cursor=3
            m.flush_critical_once(background=True)
            self.assertEqual(sum(p.stem=='ui' for p in m._critical_running),1)

    def test_quiet_archive_and_pending_status(self):
        m=self.m;m._last_critical_activity=time.monotonic()-50
        self.assertTrue(m._archive_idle())
        m.mark_dirty(101);self.assertFalse(m._archive_idle())
        m.critical_wake.clear();m._last_critical_activity=time.monotonic()-50
        self.assertTrue(m._archive_idle())
        self.add(101,'first');m._snapshot_checkpoints[('chat_101','finance')]=0
        self.assertGreater(m.critical_status()['module_pending']['finance'],0)
        m._upload=lambda cmd:None;m.flush_critical_once()
        self.assertEqual(m.critical_status()['module_pending']['finance'],0)
        self.assertEqual(m.last_critical_detail['age_precision_ms'],1)

    def test_fast_rc_checks_local_job_not_cloud(self):
        rc=RcloneRC('unused',{})
        self.addCleanup(rc.close)
        rc.ensure_started=Mock(return_value=object())
        # Same fake remote completion after 0.22 seconds, different local poll.
        def once(quick):
            begin=time.monotonic();calls=[]
            def request(session,method,params,timeout):
                calls.append(method)
                if method=='operations/copyfile':return {'jobid':1,'executeId':'a'}
                return {'finished':time.monotonic()-begin>=.22,'success':True,'executeId':'a','output':{}}
            rc._request=request
            rc.call('operations/copyfile',{},2,job=True,fast_ack=quick)
            self.assertEqual(calls.count('operations/copyfile'),1)
            self.assertTrue(all(c in ('operations/copyfile','job/status') for c in calls))
            return time.monotonic()-begin
        old=once(False);new=once(True)
        self.assertLess(new,old)
        with patch.object(rc,'call') as call:
            rc._copy_file('/tmp/a','finance24:root/critical_v2/a',5)
            self.assertTrue(call.call_args.kwargs['fast_ack'])
            rc._copy_file('/tmp/a','finance24:root/snapshot/a',5)
            self.assertFalse(call.call_args.kwargs['fast_ack'])

if __name__=='__main__':unittest.main()
