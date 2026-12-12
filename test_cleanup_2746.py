import tempfile,unittest
from pathlib import Path
from unittest.mock import patch,Mock
from contextlib import ExitStack
import bot,ui,reminder_bridge as rem
from storage import Storage
from panel_ui import PanelUI
from finance_parser import Transaction
from test_panel_2722 import TG

class Cleanup(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        self.store=Storage(Path(tmp.name));self.tg=TG();self.cid=12345;self.day='2026-11-28'
        stack=ExitStack();self.addCleanup(stack.close)
        for name,v in [('STORE',self.store),('TG',self.tg),('PANEL_UI',PanelUI()),('_EDIT_PROMPTS',{}),('DELETE_INPUT_MESSAGES',False),('REQUIRE_BACKUP_FOR_DELETE',True)]:
            stack.enter_context(patch.object(bot,name,v))
        for name in ('can_manage','chat_rules','chat_owner','_schedule_link_change'):
            stack.enter_context(patch.object(bot,name,return_value=True if name=='can_manage' else self.cid if name=='chat_owner' else None))
        stack.enter_context(patch.object(bot.MEGA,'mark_dirty'))
        self.store.add_transaction(self.cid,'original',self.day,Transaction(-10000,'ARS','old',False),11)
        self.rec=self.store.transaction_by_key(self.cid,'original')
        self.store.update_panel(self.cid,view_date=self.day,currency='ARS',view_screen='operations')
        self.store.set_interface(self.cid,'window_mode','same','finance')
        self.panel=bot.render(self.cid)
    def draft(self,active=True):
        if active:self.store.set_state(self.cid,self.cid,'record_change',record_uid=self.rec['uid'],record_revision=self.rec['revision'],state_currency='ARS')
        bot._send_edit_template(self.cid,self.rec,user_id=self.cid)
        return self.tg.counter
    def message(self,txt,mid=42):
        self.tg.messages[self.cid,mid]={'text':txt}
        bot.handle_finance_message({'chat':{'id':self.cid,'type':'private'},'from':{'id':self.cid},'message_id':mid,'text':txt})
    def edit(self,body='-250 ARS new'):
        return ui.record_edit_draft(self.rec).split('\n')[0]+'\n'+body
    def test_success_stateful(self):
        prompt=self.draft();self.tg.calls.clear();self.message(self.edit())
        self.assertEqual(self.store.transaction_by_key(self.cid,'original')['amount_minor'],-25000)
        self.assertNotIn((self.cid,prompt),self.tg.messages);self.assertNotIn((self.cid,42),self.tg.messages)
        self.assertIn((self.cid,self.panel),self.tg.messages)
        methods=[m for m,p in self.tg.calls];self.assertLess(methods.index('editMessageText'),methods.index('deleteMessage'))
        self.assertNotIn(11,[p['message_id'] for m,p in self.tg.calls if m=='deleteMessage'])
    def test_invalid_edit_keeps_input(self):
        prompt=self.draft();self.message(self.edit('-250 USD new'))
        self.assertEqual(self.store.transaction_by_key(self.cid,'original')['amount_minor'],-10000)
        self.assertIn((self.cid,prompt),self.tg.messages);self.assertIn((self.cid,42),self.tg.messages)
    def test_direct_edit(self):
        prompt=self.draft(False);self.message(self.edit());self.assertNotIn((self.cid,prompt),self.tg.messages);self.assertNotIn((self.cid,42),self.tg.messages)
        self.assertEqual(self.store.transaction_by_key(self.cid,'original')['note'],'new')
    def test_failed_panel_does_not_delete_input(self):
        prompt=self.draft();self.tg.error=('editMessageText','Network timeout');self.message(self.edit())
        self.assertEqual(self.store.transaction_by_key(self.cid,'original')['amount_minor'],-25000)
        self.assertIn((self.cid,prompt),self.tg.messages);self.assertIn((self.cid,42),self.tg.messages)
    def test_new_prompt_replaces_old(self):
        first=self.draft();second=self.draft();self.assertNotIn((self.cid,first),self.tg.messages);self.assertIn((self.cid,second),self.tg.messages)
    def test_warning_timeout(self):
        with patch.object(rem,'request',side_effect=TimeoutError),patch.object(rem.threading,'Timer') as timer:
            self.assertFalse(rem.relay(bot,self.cid,{}))
            mid=self.tg.counter;self.assertIn((self.cid,mid),self.tg.messages)
            seconds,callback=timer.call_args.args
            self.assertEqual(seconds,5);timer.return_value.start.assert_called_once()
            callback(*timer.call_args.kwargs['args']);self.assertNotIn((self.cid,mid),self.tg.messages)
            self.assertIn((self.cid,self.panel),self.tg.messages)

if __name__=='__main__':unittest.main()
