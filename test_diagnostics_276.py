"""2.7.6: backup-chat zero, event-driven MEGA and cumulative count regression."""
import unittest,tempfile,os
from pathlib import Path
from unittest.mock import patch
import bot
from mega_backup import MegaSnapshots
from storage import Storage
from finance_parser import Transaction

class Diagnostics276(unittest.TestCase):
    def test_zero_telegram_chat_skipped(self):
        calls=[]
        with patch.object(bot.TG,'call',side_effect=lambda *a,**kw:calls.append((a,kw))):
            self.assertIsNone(bot.safe_call('sendMessage',{'chat_id':0,'text':'bad'}))
            self.assertIsNone(bot.safe_call('sendMessage',{'chat_id':'000','text':'bad'}))
            self.assertEqual(calls,[])
            bot.safe_call('sendMessage',{'chat_id':-1001122,'text':'ok'})
            self.assertEqual(len(calls),1)
    def test_zero_backup_chat_cannot_trigger_remote_send(self):
        class Fake:
            def __init__(self):self.calls=[]
            def call(self,method,params=None,timeout=5):self.calls.append((method,params))
        fake=Fake()
        with patch.object(bot,'BACKUP_CHAT_ID','0'),patch.object(bot,'OWNER_ID',555),\
             patch.object(bot,'chat_owner',return_value=555),patch.object(bot,'TG',fake):
            self.assertFalse(bot.archive_remote(555,3,'2026-11-24',Transaction(0,'ARS','',False),'tg:555:3'))
            self.assertEqual(fake.calls,[])
    def test_poll_is_immediate_on_change_but_idle_check_15(self):
        with tempfile.TemporaryDirectory() as root:
            env={'MEGA_ENABLED':'1','MEGA_BACKUP_DIR_MINI_1':'safe', 'MEGA_EMAIL':'a','MEGA_PASSWORD':'b'}
            mega=MegaSnapshots(root,environ=env)
            self.assertEqual(mega.critical_poll,15)
            self.assertFalse(mega.critical_wake.is_set())
            mega.mark_dirty()
            self.assertTrue(mega.critical_wake.is_set())
    def test_new_change_count_not_cumulative_length(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);store=Storage(root)
            env={'MEGA_ENABLED':'1','MEGA_BACKUP_DIR_MINI_1':'safe'}
            mega=MegaSnapshots(root,environ=env)
            # replace upload with an acknowledged test stub so only DB behavior is tested
            mega._rclone_env={}
            mega._upload=lambda cmd:None
            mega._archive_previous_snapshots=lambda stamp:None
            store.add_transaction(100,'base','2026-11-24',Transaction(100,'ARS','base',False),1)
            mega.snapshot()
            store.add_transaction(100,'one','2026-11-24',Transaction(1,'ARS','one',False),2)
            self.assertEqual(mega.flush_critical_once(),1)
            store.add_transaction(100,'two','2026-11-24',Transaction(2,'ARS','two',False),3)
            self.assertEqual(mega.flush_critical_once(),1)
            self.assertEqual(mega.flush_critical_once(),0)

if __name__=='__main__':unittest.main()
