import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import bot
import ui
from storage import Storage

class DummyRules:
    def account_started(self):return True

class FakeTG:
    def __init__(self):self.calls=[];self.counter=100
    def call(self,method,params=None,timeout=5):
        self.calls.append((method,params or {}))
        if method=='sendMessage':
            self.counter+=1
            return {'message_id':self.counter}
        return True

class IntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store=Storage(Path(self.tmp.name))
        self.cid=345678
    def test_direct_document_proposes_restore(self):
        msg={'chat':{'id':self.cid,'type':'private'},'from':{'id':self.cid},'message_id':42,
             'document':{'file_id':'abcdef','file_name':'finance.sqlite3.gz','file_size':123}}
        with patch.object(bot,'tenant_rules',return_value=DummyRules()),\
             patch.object(bot,'remember_for_system_owner',return_value=False),\
             patch.object(bot,'can_manage',return_value=True),\
             patch.object(bot,'restore_menu_action',return_value=True) as offered:
            bot.handle_message(msg)
        self.assertEqual(offered.call_count,1)
        self.assertIn('document',offered.call_args.args[3])
    def test_panel_and_button(self):
        fake=FakeTG()
        with patch.object(bot,'STORE',self.store), patch.object(bot,'TG',fake), patch.object(bot,'KEEP_KEYBOARD_MESSAGE',True):
            result=bot.panel_write(self.cid,'Баланс',ui.keyboard([['🏠 Сегодня','📅 Календарь']]))
            self.assertEqual(result,fake.counter)
            self.assertEqual(self.store.panel(self.cid)['message_id'],result)
            self.assertEqual(len(fake.calls),1)
            self.assertEqual(fake.calls[0][0],'sendMessage')
            self.assertIn('keyboard',fake.calls[0][1]['reply_markup'])
            self.assertTrue(fake.calls[0][1]['text'].startswith('Баланс\n\n<i>'))
            self.assertEqual(fake.calls[0][1]['reply_markup']['keyboard'][0][0]['text'],'🏠 Сегодня')

    def test_lower_keyboard_navigation_edits_panel(self):
        fake=FakeTG()
        with patch.object(bot,'STORE',self.store), patch.object(bot,'TG',fake), patch.object(bot,'KEEP_KEYBOARD_MESSAGE',True):
            self.store.set_interface(self.cid,'window_mode','same')
            original=bot.panel_write(self.cid,'Сегодня',ui.keyboard([['🏠 Сегодня']]))
            old_dock=self.store.panel(self.cid)['inline_message_id']
            fake.calls.clear()
            changed=bot.panel_write(self.cid,'Календарь',ui.keyboard([['📅 Календарь']]),force_keyboard=True)
            self.assertEqual(original,changed)
            self.assertEqual([m for m,p in fake.calls],['sendMessage','editMessageText','deleteMessage'])
            self.assertEqual(fake.calls[0][1]['reply_markup']['keyboard'][0][0]['text'],'📅 Календарь')
            self.assertEqual(fake.calls[2][1]['message_id'],old_dock)
            self.assertEqual(self.store.panel(self.cid)['message_id'],changed)

    def test_lower_keyboard_refuses_hybrid_callback(self):
        fake=FakeTG()
        with patch.object(bot,'STORE',self.store), patch.object(bot,'TG',fake), \
            patch.object(bot,'can_manage',return_value=True), \
            patch.object(bot,'open_dashboard',return_value=None) as dashboard:
            bot.handle_callback({'id':'cb','from':{'id':self.cid},
                'message':{'chat':{'id':self.cid,'type':'private'},'message_id':42},
                'data':'h:000000000000000000000000'})
            self.assertEqual(fake.calls[0][0],'answerCallbackQuery')
            dashboard.assert_called_once()

if __name__=='__main__':unittest.main()
