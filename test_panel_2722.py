"""Exercise 2.7.23 routers with a Telegram emulator enforcing edit rules."""
import tempfile
import threading
import unittest
from unittest.mock import patch
from storage import Storage
from panel_ui import PanelUI
import bot
import ui


class TG:
    def __init__(self):
        self.calls=[]; self.counter=100; self.messages={}; self.error=None
    def call(self,method,p=None,timeout=5):
        p=p or {}; self.calls.append((method,p))
        if self.error and method==self.error[0]:
            _,msg=self.error; self.error=None
            raise bot.TelegramError(msg,400)
        if method=='sendMessage':
            self.counter+=1; self.messages[(p['chat_id'],self.counter)]=dict(p)
            return {'message_id':self.counter}
        if method in ('editMessageText','editMessageReplyMarkup'):
            k=(p['chat_id'],p['message_id']);old=self.messages.get(k)
            if old is None:raise bot.TelegramError('Bad Request: message to edit not found',400)
            if 'keyboard' in old.get('reply_markup',{}):raise bot.TelegramError("Bad Request: message can't be edited",400)
            old.update(p);return True
        if method=='deleteMessage':
            self.messages.pop((p['chat_id'],p['message_id']),None)
        return True


class EditFirst(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        self.store=Storage(tmp.name);self.tg=TG();self.cid=1234
        self.controller=PanelUI()
        for name,value in [('STORE',self.store),('TG',self.tg),('PANEL_UI',self.controller),('KEEP_KEYBOARD_MESSAGE',True)]:
            p=patch.object(bot,name,value);p.start();self.addCleanup(p.stop)
        self.store.set_interface(self.cid,'window_mode','same')
        self.markup=ui.keyboard([['🏠 Сегодня']]);self.hybrid=bot.BUILD_NAME=='mini_klav_2'
    def write(self,text='A',markup=None,**kw):
        return bot.panel_write(self.cid,text,self.markup if markup is None else markup,**kw)
    def methods(self):return [m for m,p in self.tg.calls]
    def test_first_panel(self):
        mid=self.write();panel=self.store.panel(self.cid)
        self.assertEqual(mid,panel['message_id']);self.assertNotEqual(mid,panel['inline_message_id'])
        self.assertEqual(self.methods(),['sendMessage','sendMessage'])
        self.assertIn('keyboard',self.tg.calls[0][1]['reply_markup'])
        self.assertEqual(self.tg.calls[1][1].get('reply_markup',{}).get('inline_keyboard',[]),[]);self.assertTrue(self.tg.calls[1][1]['text'].startswith('A\n\n<i>'))
        self.tg.calls.clear();self.assertEqual(self.write('B',force_keyboard=True),mid)
        self.assertEqual(self.methods(),['editMessageText'])
    def test_unchanged_render_checks_existence(self):
        self.write();self.tg.calls.clear();self.write(force_keyboard=True)
        self.assertEqual(self.methods(),['editMessageText'])
    def test_keyboard_only(self):
        mid=self.write();old_dock=self.store.panel(self.cid)['inline_message_id'];self.tg.calls.clear()
        new=ui.keyboard([['📅 Календарь']]);self.assertEqual(self.write(markup=new),mid)
        self.assertEqual(self.methods(),['sendMessage','editMessageText','deleteMessage'])
        self.assertEqual(self.tg.calls[-1][1]['message_id'],old_dock)
        self.tg.calls.clear();self.write(markup=new);self.assertEqual(self.methods(),['editMessageText'])
    def test_legacy_panel_migration(self):
        for combined_id in (False,True):
            old=self.tg.call('sendMessage',{'chat_id':self.cid,'text':'old','reply_markup':self.markup})['message_id']
            self.store.update_panel(self.cid,message_id=old,inline_message_id=old if combined_id else None)
            self.tg.calls.clear();mid=self.write();self.assertNotEqual(mid,old)
            self.assertNotIn((self.cid,old),self.tg.messages)
            self.assertNotEqual(mid,self.store.panel(self.cid)['inline_message_id'])
    def test_2722_migration_removes_technical_carrier(self):
        old_dock=self.tg.call('sendMessage',{'chat_id':self.cid,'text':'⌨️ Меню','reply_markup':self.markup})['message_id']
        old_mid=self.tg.call('sendMessage',{'chat_id':self.cid,'text':'old'})['message_id']
        self.store.update_panel(self.cid,message_id=old_mid,inline_message_id=old_dock)
        self.tg.calls.clear();self.assertEqual(self.write(),old_mid)
        self.assertNotIn((self.cid,old_dock),self.tg.messages);self.assertEqual(len(self.tg.messages),2)
    def test_deleted_panel_recreate(self):
        old=self.write();del self.tg.messages[(self.cid,old)]
        self.tg.calls.clear();mid=self.write('B')
        self.assertNotEqual(mid,old);self.assertEqual(self.methods(),['editMessageText','sendMessage','sendMessage','deleteMessage'])
    def test_deleted_unchanged_panel_recovers(self):
        old=self.write();del self.tg.messages[(self.cid,old)];new=self.write()
        self.assertNotEqual(old,new);self.assertIn((self.cid,new),self.tg.messages)
        self.assertEqual(self.store.panel(self.cid)['message_id'],new);self.assertEqual(len(self.tg.messages),2)
    def test_deleted_all_messages_recovers_keyboard_and_panel(self):
        old=self.write();self.tg.messages.clear();self.tg.calls.clear();new=self.write();panel=self.store.panel(self.cid)
        self.assertNotEqual(old,new);self.assertIn((self.cid,new),self.tg.messages)
        self.assertIn((self.cid,panel['inline_message_id']),self.tg.messages);self.assertEqual(len(self.tg.messages),2)
    def test_failed_recovery_does_not_edit_dead_id_again(self):
        old=self.write();del self.tg.messages[(self.cid,old)];self.tg.error=('sendMessage','Network timeout')
        self.write();self.assertIsNone(self.store.panel(self.cid)['message_id'])
        self.tg.calls.clear();new=self.write();self.assertNotEqual(old,new)
        self.assertIn((self.cid,new),self.tg.messages);self.assertNotIn('editMessageText',self.methods())
    def test_deleted_panel_markup_only_change(self):
        old=self.write();self.tg.messages.clear();self.tg.calls.clear()
        new=self.write(markup=ui.keyboard([['📅 Календарь']]))
        self.assertNotEqual(old,new);self.assertIn((self.cid,new),self.tg.messages)
    def test_ambiguous_request_no_duplicate_and_next_render_reconciles(self):
        mid=self.write();self.tg.calls.clear();self.tg.error=('editMessageText','Network timeout')
        self.assertEqual(self.write('B'),mid);self.assertEqual(self.methods(),['editMessageText'])
        self.tg.calls.clear();self.write('B');self.assertEqual(self.methods(),['editMessageText'])
    def test_not_modified_is_ack(self):
        self.write();self.tg.calls.clear();self.tg.error=('editMessageText','Bad Request: message is not modified')
        self.write('B');self.write('B');self.assertEqual(self.methods(),['editMessageText','editMessageText'])
    def test_start_refresh(self):
        mid=self.write();self.tg.calls.clear();self.controller.refresh(self.store,self.cid)
        self.assertEqual(self.write(),mid);self.assertEqual(self.methods(),['sendMessage','editMessageText','deleteMessage'])
    def test_dock_failure_does_not_publish_incompatible_screen(self):
        self.tg.error=('sendMessage','Network timeout');self.assertIsNone(self.write());self.assertEqual(self.methods(),['sendMessage'])
        self.tg.calls.clear();self.assertTrue(self.write());self.assertEqual(self.methods(),['sendMessage','sendMessage'])
    def test_stale_render_discarded(self):
        self.write();self.tg.calls.clear();old=self.controller.begin(self.store,self.cid);new=self.controller.begin(self.store,self.cid)
        self.write('new',generation=new);self.write('old',generation=old)
        self.assertEqual(self.methods(),['editMessageText']);self.assertTrue(self.tg.calls[0][1]['text'].startswith('new\n\n<i>'))
    def test_latest_publishes_before_slow_edit_and_independent_chat(self):
        self.write();self.tg.calls.clear()
        entered=threading.Event();release=threading.Event();errors=[];original=self.tg.call
        def blocked(m,p=None,timeout=5):
            if m in ('editMessageText','sendMessage') and p.get('text','').split('\n\n<i>')[0]=='slow':
                entered.set();release.wait(5)
            return original(m,p,timeout)
        self.tg.call=blocked
        def old():
            try:self.write('slow')
            except Exception as e:errors.append(e)
        worker=threading.Thread(target=old);worker.start()
        try:
            self.assertTrue(entered.wait(2));self.write('middle');self.write('latest')
            self.assertTrue(bot.panel_write(self.cid+1,'other',self.markup))
            self.assertTrue(worker.is_alive())
            mid=self.store.panel(self.cid)['message_id'];self.assertTrue(self.tg.messages[self.cid,mid]['text'].startswith('latest\n\n<i>'))
        finally:release.set();worker.join(5)
        self.assertFalse(errors);self.assertFalse(worker.is_alive())
        edits=[p['text'].split('\n\n<i>')[0] for m,p in self.tg.calls if m in ('editMessageText','sendMessage') and p['chat_id']==self.cid]
        self.assertEqual(edits[:2],['middle','latest']);mid=self.store.panel(self.cid)['message_id'];self.assertTrue(self.tg.messages[(self.cid,mid)]['text'].startswith('latest\n\n<i>'))
    def test_lower_no_inline(self):
        mid=self.write();self.assertEqual(self.tg.messages[(self.cid,mid)].get('reply_markup',{}).get('inline_keyboard',[]),[])
    def test_restart_refreshes_keyboard(self):
        mid=self.write();self.tg.calls.clear()
        with patch.object(bot,'PANEL_UI',PanelUI()):self.assertEqual(self.write(),mid)
        self.assertEqual(self.methods(),['sendMessage','editMessageText','deleteMessage'])
    def test_keyboard_failure_keeps_previous_window(self):
        old=self.write();self.tg.calls.clear();self.tg.error=('sendMessage','Network timeout')
        self.assertEqual(self.write('B',markup=ui.keyboard([['📅 Календарь']])),old)
        self.assertEqual(self.methods(),['sendMessage']);self.assertIn((self.cid,old),self.tg.messages)
    def test_consumed_button_deleted_after_edit(self):
        mid=self.write();self.tg.calls.clear()
        msg={'chat':{'id':self.cid,'type':'private'},'from':{'id':self.cid},'message_id':42,'text':'🏠 Сегодня'}
        def consume(*args):self.write('B');return True
        with patch.object(bot,'can_manage',return_value=True),patch.object(bot,'handle_menu',side_effect=consume),patch.object(bot,'DELETE_INPUT_MESSAGES',False),patch.object(bot,'REQUIRE_BACKUP_FOR_DELETE',True):
            bot.handle_finance_message(msg)
        self.assertEqual(self.methods(),['editMessageText','deleteMessage'])
        self.assertEqual(self.tg.calls[0][1]['message_id'],mid);self.assertEqual(self.tg.calls[1][1]['message_id'],42)
        self.assertTrue(msg['_control_consumed'])

if __name__=='__main__':unittest.main()
