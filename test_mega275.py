"""2.7.5 offline end-to-end MEGA disaster-recovery regression suite."""
import gzip
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch
from finance_parser import Transaction
from mega_backup import MegaSnapshots
from mega_restore_v275 import restore_from_mega,ColdRestoreError
from forwarding_sql import ForwardStore,ForwardEngine
from storage import Storage

class Mega275Tests(unittest.TestCase):
    def setUp(self):
        self.ctx=tempfile.TemporaryDirectory();self.addCleanup(self.ctx.cleanup)
        self.root=Path(self.ctx.name)
        self.cloud=self.root/'remote';self.cloud.mkdir()
        self.local=self.root/'local'
        fake=Path(__file__).with_name('fake_rclone_275.py')
        self.env={'MEGA_ENABLED':'1','MEGA_BACKUP_DIR_MINI_1':'bot1',
                  'MEGA_EMAIL':'unused','MEGA_PASSWORD':'unused',
                  'RCLONE_BIN':str(fake)}
        self.mega=MegaSnapshots(self.local,environ=self.env)
        self.mega._rclone_env=dict(os.environ,FAKE_MEGA_ROOT=str(self.cloud))
        self.cid=111222
        self.fin=Storage(self.local)
        self.fwd=ForwardStore(self.local,self.cid)

    def event(self,key,amount):
        return self.fin.add_transaction(self.cid,key,'2026-11-24',
            Transaction(amount,'ARS',key,False),int(amount) or 1)

    def test_snapshot_manifest_and_incremental_cold_restore(self):
        self.event('base',-300)
        self.fwd.set_route(self.cid,9876,'normal',True)
        self.fin.panel(self.cid)
        self.assertGreaterEqual(self.mega.snapshot(),2)
        snap=self.mega._active_stamp
        manifest=json.loads((self.cloud/'bot1/finance_2_6'/snap/'manifest.json').read_text())
        self.assertEqual(manifest['kind'],'pereprava_snapshot_v2')
        self.assertEqual(len(manifest['files']),3)
        self.event('delta1',100)
        self.assertGreater(self.mega.flush_critical_once(),0)
        self.event('delta2',0)
        self.assertGreater(self.mega.flush_critical_once(),0)
        critical=self.cloud/'bot1/finance_2_6/critical_v2'/f'chat_{self.cid}'/'finance'/'active'
        self.assertEqual(len(list(critical.glob('*.json.gz'))),2)
        # Simulate free Render losing its entire local filesystem.
        import shutil
        shutil.rmtree(self.local)
        recreated=MegaSnapshots(self.local,environ=self.env)
        recreated._rclone_env=self.mega._rclone_env
        result=restore_from_mega(recreated)
        self.assertTrue(result['verified']);self.assertEqual(result['critical_applied'],2)
        store=Storage(self.local)
        self.assertEqual([store.transaction_by_key(self.cid,k)['amount_minor']
                         for k in ('base','delta1','delta2')],[-300,100,0])
        self.assertTrue(ForwardStore(self.local,self.cid).get_route(self.cid,9876)['normal_enabled'])
        self.assertEqual(recreated._active_stamp,snap)

    def test_no_commit_marker_means_legacy_only(self):
        self.event('before',250)
        self.mega.snapshot()
        stamp=self.mega._active_stamp
        marker=self.cloud/'bot1/finance_2_6'/stamp/'manifest.json'
        marker.unlink()
        import shutil
        shutil.rmtree(self.local)
        neo=MegaSnapshots(self.local,environ=self.env);neo._rclone_env=self.mega._rclone_env
        result=restore_from_mega(neo)
        self.assertFalse(result['verified'])
        self.assertEqual(Storage(self.local).transaction_by_key(self.cid,'before')['amount_minor'],250)

    def test_corrupt_snapshot_rejected_without_local_publish(self):
        self.event('before',250)
        self.mega.snapshot()
        stamp=self.mega._active_stamp
        path=self.cloud/'bot1/finance_2_6'/stamp/f'chat_{self.cid}'/'finance.sqlite3.gz'
        path.write_bytes(b'bad archive')
        import shutil
        shutil.rmtree(self.local)
        neo=MegaSnapshots(self.local,environ=self.env);neo._rclone_env=self.mega._rclone_env
        with self.assertRaises(ColdRestoreError):restore_from_mega(neo)
        self.assertFalse(any(self.local.glob('chat_*/*.sqlite3')))

    def test_snapshot_retains_unsnapped_changes_until_critical_ack(self):
        self.event('base',250)
        self.mega.snapshot()
        self.event('after',999)
        path=self.local/f'chat_{self.cid}'/'finance.sqlite3'
        with sqlite3.connect(path) as db:
            count=db.execute('SELECT COUNT(*) FROM critical_events').fetchone()[0]
        self.assertEqual(count,1)
        self.mega.flush_critical_once()
        with sqlite3.connect(path) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM critical_events').fetchone()[0],1)

    def test_independent_folders_from_render(self):
        other=MegaSnapshots(self.local,environ={**self.env,'MEGA_BACKUP_DIR_MINI_1':'other-folder'})
        self.assertNotEqual(other.remote_dir,self.mega.remote_dir)
        self.assertEqual(self.mega.period_seconds,12*3600)

class BatchForwardTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.fin=Storage(self.root);self.rules=ForwardStore(self.root,999)
        self.rules.set_route(-10011,-10022,'normal',True)
        class TG:
            def __init__(self):self.calls=[];self.nextid=500
            def call(self,method,args,timeout=0):
                self.calls.append((method,args))
                if method in ('copyMessages','forwardMessages'):
                    return [{'message_id':self.nextid+i} for i in range(len(args['message_ids']))]
                self.nextid+=1
                return {'message_id':self.nextid}
        self.tg=TG();self.engine=ForwardEngine(self.rules,self.fin,self.tg)
        self.engine.album_delay=0.08

    def test_album_is_single_copy_messages_and_keeps_order(self):
        for mid in (102,101,103):
            self.engine.schedule({'chat':{'id':-10011},'message_id':mid,
                                  'media_group_id':'g123','photo':[{'file_id':'x'}]})
        time.sleep(0.3)
        calls=[x for x in self.tg.calls if x[0]=='copyMessages']
        self.assertEqual(len(calls),1)
        self.assertEqual(calls[0][1]['message_ids'],[101,102,103])
        with self.rules.connection(-10011) as db:
            result=list(db.execute('SELECT status FROM deliveries ORDER BY source_message'))
        self.assertEqual([r[0] for r in result],['sent']*3)

    def test_forwarded_burst_without_media_group_is_direct(self):
        for mid in (201,202,203):
            self.engine.schedule({'chat':{'id':-10011},'message_id':mid,
                'text':'forwarded','forward_origin':{'type':'user','sender_user':{'id':123}}})
        time.sleep(0.3)
        calls=[x for x in self.tg.calls if x[0]=='forwardMessage']
        self.assertEqual(len(calls),3)
        self.assertEqual(sorted(x[1]['message_id'] for x in calls),[201,202,203])
        self.assertFalse(self.engine._albums)

    def test_forwarded_content_uses_forward_message(self):
        msg={'chat':{'id':-10011},'message_id':12,'text':'forwarded',
             'forward_origin':{'type':'user','sender_user':{'id':99}}}
        self.engine.deliver(msg,{'dest_chat':-10022,'normal_enabled':1,'finance_enabled':0})
        self.assertEqual(self.tg.calls[0][0],'forwardMessage')

if __name__=='__main__':unittest.main()
