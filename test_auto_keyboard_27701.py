"""Model a Telegram client consuming one-time markup independently of the server cache."""
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path
import bot, ui
from storage import Storage
from panel_ui import PanelUI
from test_panel_2722 import TG

class Client(TG):
    def __init__(self):
        super().__init__();self.visible={};self.carriers={}
    def call(self,method,p=None,timeout=5):
        result=super().call(method,p,timeout)
        cid=p.get('chat_id')
        if method=='sendMessage' and 'keyboard' in p.get('reply_markup',{}):
            self.visible[cid]=True;self.carriers[cid]=(result['message_id'],p['reply_markup'])
        if method=='deleteMessage' and self.carriers.get(cid,(None,None))[0]==p['message_id']:
            self.visible[cid]=False
        return result
    def tap(self,cid):
        if self.carriers[cid][1]['one_time_keyboard']:self.visible[cid]=False

class AutoKeyboard(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory();self.addCleanup(t.cleanup)
        self.store=Storage(Path(t.name));self.client=Client();self.cid=1234
        for name,value in [('STORE',self.store),('TG',self.client),('PANEL_UI',PanelUI()),('KEEP_KEYBOARD_MESSAGE',True)]:
            p=patch.object(bot,name,value);p.start();self.addCleanup(p.stop)
        self.store.set_interface(self.cid,'window_mode','same')
        self.store.set_keyboard_mode(self.cid,'auto')
        self.kb=ui.keyboard([['🏠 Сегодня']])
    def write(self,cid=None,**kw):
        return bot.panel_write(cid or self.cid,'Окно',self.kb,**kw)
    def test_same_rows_after_each_tap(self):
        mid=self.write()
        for _ in range(3):
            prev=self.store.panel(self.cid)['inline_message_id'];self.client.tap(self.cid)
            self.assertFalse(self.client.visible[self.cid]);self.client.calls.clear()
            self.assertEqual(self.write(),mid);self.assertTrue(self.client.visible[self.cid])
            self.assertEqual([m for m,p in self.client.calls],['sendMessage','editMessageText','deleteMessage'])
            self.assertNotEqual(self.store.panel(self.cid)['inline_message_id'],prev)
            self.assertEqual(len(self.client.messages),2)
    def test_new_window_combines_keyboard_and_text(self):
        self.store.set_interface(self.cid,'window_mode','new');mid=self.write();self.client.tap(self.cid)
        self.client.calls.clear();new=self.write()
        self.assertGreater(new,mid);self.assertTrue(self.client.visible[self.cid]);self.assertEqual(len(self.client.messages),1)
        self.assertEqual([m for m,p in self.client.calls],['sendMessage','deleteMessage'])
    def test_failure_retry_and_old_carrier_retained(self):
        mid=self.write();self.client.tap(self.cid);old=self.store.panel(self.cid)['inline_message_id']
        self.client.error=('sendMessage','Network timeout')
        self.assertEqual(self.write(),mid);self.assertFalse(self.client.visible[self.cid]);self.assertIn((self.cid,old),self.client.messages)
        self.assertEqual(self.write(),mid);self.assertTrue(self.client.visible[self.cid]);self.assertNotIn((self.cid,old),self.client.messages)
    def test_auto_retains_carrier_even_legacy_cleanup_flag(self):
        with patch.object(bot,'KEEP_KEYBOARD_MESSAGE',False):
            self.write();self.assertTrue(self.client.visible[self.cid]);self.client.tap(self.cid);self.write()
            self.assertTrue(self.client.visible[self.cid]);self.assertEqual(len(self.client.messages),2)
    def test_other_modes_no_extra_requests(self):
        for mode in ('manual','persistent'):
            self.store.set_keyboard_mode(self.cid,mode);self.write();self.client.calls.clear();self.write(force_keyboard=True)
            self.assertEqual([m for m,p in self.client.calls],['editMessageText'])
    def test_restart_and_independent_chat(self):
        other=self.cid+1;self.store.set_interface(other,'window_mode','same');self.write(other);self.write();self.client.tap(self.cid)
        with patch.object(bot,'PANEL_UI',PanelUI()):self.write()
        self.assertTrue(self.client.visible[self.cid]);self.client.calls.clear();self.write(other)
        self.assertEqual([m for m,p in self.client.calls],['editMessageText'])
    def test_inline_no_reply_keyboard_rearm(self):
        self.write();self.store.set_interface(self.cid,'interface_mode','inline');self.client.calls.clear();self.write()
        self.assertFalse(any('keyboard' in p.get('reply_markup',{}) for m,p in self.client.calls))
    def test_hybrid_auto_rearms(self):
        self.store.set_interface(self.cid,'interface_mode','hybrid');self.write();self.client.tap(self.cid);self.write()
        self.assertTrue(self.client.visible[self.cid])

if __name__=='__main__':unittest.main()
