import time,unittest,tempfile,sqlite3
from contextlib import closing
from unittest.mock import patch
import bot,ui,fast_engine,restore
from storage import Storage
from finance_parser import Transaction
from test_operations_stable_2766 import StableOperations

class Ultra(StableOperations):
    def expire_state(self):
        with closing(self.store.connect(self.cid,'ui')) as db:db.execute('UPDATE states SET expires_at=?',(time.time()-1,))
    def test_direct_toggle_only_markup(self):
        mid=self.open_mode('inline');before=self.tg.messages[self.cid,mid]['text'];self.tg.calls.clear()
        button=next(b for row in self.markup(mid) for b in row if b['callback_data'].startswith('o:t:'))
        with patch.object(self.store,'interface_action',wraps=self.store.interface_action) as lookup:self.click(mid,button['text']);lookup.assert_not_called()
        self.assertEqual(self.tg.messages[self.cid,mid]['text'],before)
        self.assertIn('editMessageReplyMarkup',[m for m,p in self.tg.calls]);self.assertNotIn('editMessageText',[m for m,p in self.tg.calls])
    def test_expired_bulk_confirmation_never_deletes(self):
        mid=self.open_mode('inline');self.click(mid,ui.operation_caption_rows([self.rec])[0][2]);self.click(mid,'🗑 Выбранные (1)');self.expire_state()
        self.click(mid,'✅ Удалить выбранное')
        self.assertIsNotNone(self.store.transaction_by_uid(self.cid,self.rec['uid']));self.assertEqual(self.store.bulk_candidates(self.cid,self.cid),[])
    def test_expired_edit_never_becomes_new_finance(self):
        prompt=self.draft();self.expire_state();self.message(self.edit('-999 ARS late'))
        self.assertEqual(self.store.transaction_by_key(self.cid,'original')['amount_minor'],-10000)
        self.assertEqual(self.store.day_operation_count(self.cid,self.day,'ARS'),1)
        self.assertNotIn((self.cid,prompt),self.tg.messages)
    def test_expired_bulk_without_confirm_does_not_swallow_new_operation(self):
        self.store.toggle_bulk_uid(self.cid,self.cid,self.rec['uid'],'ARS')
        with closing(self.store.connect(self.cid,'ui')) as db:db.execute('UPDATE ui_deadlines SET expires_at=?',(time.time()-1,))
        self.assertFalse(bot._expire_interface(self.cid,self.cid,'-100 ARS food'))
        self.assertEqual(self.store.bulk_candidates(self.cid,self.cid),[])
    def test_individual_timer_ui(self):
        bot.set_screen(self.cid,'settings');bot.handle_menu(self.cid,self.cid,ui.TIMER_HOME)
        bot.handle_menu(self.cid,self.cid,'⏱ 1. Редактирование записи: 120 сек')
        self.assertEqual(self.store.panel(self.cid)['view_screen'],'timer_item')
        bot.handle_menu(self.cid,self.cid,'⏱ 30 сек')
        self.assertEqual(self.store.timers(self.cid)['edit'],30);self.assertEqual(self.store.timers(self.cid+1)['edit'],120)
    def test_keyset_anchor_stays_during_toggle(self):
        self.add(20);mid=self.open_mode('inline');self.click(mid,'Список записей ▶️');p=self.store.panel(self.cid);anchor=p['operation_anchor'];self.assertIsNotNone(anchor)
        b=next(b for row in self.markup(mid) for b in row if b['callback_data'].startswith('o:t:'));self.click(mid,b['text'])
        self.assertEqual(self.store.panel(self.cid)['operation_anchor'],anchor)
        self.click(mid,'◀️ Список записей');self.assertIsNone(self.store.panel(self.cid)['operation_anchor'])
    def test_stale_revision_cannot_select_updated_record(self):
        mid=self.open_mode('inline');b=next(b for row in self.markup(mid) for b in row if b['callback_data'].startswith('o:t:'))
        with closing(self.store.connect(self.cid)) as db:db.execute('UPDATE ledger SET revision=revision+1 WHERE uid=?',(self.rec['uid'],))
        self.click(mid,b['text']);self.assertEqual(self.store.bulk_candidates(self.cid,self.cid),[])
    def test_disabled_timer_and_expired_prompt_claim(self):
        self.store.set_timer(self.cid,'edit',0);prompt=self.draft();self.assertEqual(self.store.state_deadline(self.cid,self.cid),0)
        self.assertFalse(self.store.claim_expired_prompt(self.cid,self.cid,prompt,0));self.assertIsNotNone(self.store.state(self.cid,self.cid))
        self.store.set_timer(self.cid,'edit',1);prompt=self.draft();self.expire_state();deadline=self.store.state_deadline(self.cid,self.cid)
        self.assertTrue(self.store.claim_expired_prompt(self.cid,self.cid,prompt,deadline));self.assertIsNotNone(self.store.state(self.cid,self.cid))
    def test_timer_settings_export_and_timeout_context(self):
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            a=Path(tmp)/'a.zip';self.store.set_timer(self.cid,'edit',42);self.store.set_timer(self.cid,'sqlite',3);self.store.set_timer(self.cid,'ack',2)
            restore.export_business(self.store.root,a,[self.cid]);out=Path(tmp)/'out';restore.import_full(a,out)
            store=Storage(out);self.assertEqual(store.timers(self.cid)['edit'],42)
            token=fast_engine.TIMEOUT_CONTEXT.set((self.cid,store.timers(self.cid)))
            try:
                with closing(store.connect(self.cid)) as db:self.assertEqual(db.execute('PRAGMA busy_timeout').fetchone()[0],3000)
                self.assertEqual(fast_engine.telegram_timeout('answerCallbackQuery',{},5),2)
                self.assertEqual(fast_engine.request_timeout('sqlite',self.cid+1),1)
            finally:fast_engine.TIMEOUT_CONTEXT.reset(token)

if __name__=='__main__':unittest.main()
