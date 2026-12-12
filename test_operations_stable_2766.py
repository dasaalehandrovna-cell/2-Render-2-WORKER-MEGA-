"""Stable operation panels regardless of the general window mode."""
import threading
import unittest
from unittest.mock import patch

import bot
import ui
from finance_parser import Transaction
import test_cleanup_2746 as fixtures


class StableOperations(fixtures.Cleanup):
    def add(self,n):
        for i in range(n):
            self.store.add_transaction(self.cid,f'extra:{i}',self.day,
                Transaction(-20000-i,'ARS',f'item_{i}',False),20+i)

    def open_mode(self,mode,window='new'):
        self.store.set_interface(self.cid,'window_mode',window,'finance')
        self.store.set_interface(self.cid,'interface_mode',mode,'finance')
        return bot.set_screen(self.cid,'operations',operation_page=0)

    def markup(self,mid):
        return self.tg.messages[self.cid,mid]['reply_markup']['inline_keyboard']

    def click(self,mid,label):
        button=next(b for row in self.markup(mid) for b in row if b['text']==label)
        bot.handle_callback({'id':'test','from':{'id':self.cid},'message':{
            'chat':{'id':self.cid,'type':'private'},'message_id':mid},'data':button['callback_data']})

    def assert_same(self,mid,allow_dock=False):
        self.assertEqual(self.store.panel(self.cid)['message_id'],mid)
        self.assertFalse(any(m=='sendMessage' and (not allow_dock or 'keyboard' not in p.get('reply_markup',{}))
                             for m,p in self.tg.calls))

    def test_checkbox_pagination_confirmation_and_cancel_both_modes(self):
        self.add(11)
        for mode in ('hybrid','inline'):
            with self.subTest(mode=mode):
                self.store.clear_bulk(self.cid,self.cid)
                mid=self.open_mode(mode)
                visible,_=self.store.entries(self.cid,self.day,'ARS',limit=7)
                first,_,checkbox=ui.operation_caption_rows(visible)[0]
                self.tg.calls.clear()
                self.click(mid,checkbox)
                self.assert_same(mid)
                self.assertEqual(self.store.bulk_candidates(self.cid,self.cid),[first['id']])
                self.click(mid,'Список записей ▶️')
                self.assert_same(mid)
                self.assertEqual(self.store.bulk_candidates(self.cid,self.cid),[first['id']])
                self.click(mid,'🗑 Выбранные (1)')
                self.assertEqual(self.store.panel(self.cid)['view_screen'],'bulk_confirm')
                self.assert_same(mid,allow_dock=True)
                self.click(mid,'❌ Отмена удаления')
                self.assertEqual(self.store.panel(self.cid)['view_screen'],'operations')
                self.assert_same(mid,allow_dock=True)
                self.assertEqual(self.store.bulk_candidates(self.cid,self.cid),[])

    def test_checkbox_on_and_off_same_window(self):
        for mode in ('hybrid','inline'):
            mid=self.open_mode(mode)
            self.tg.calls.clear()
            _,_,off=ui.operation_caption_rows([self.rec])[0]
            _,_,on=ui.operation_caption_rows([self.rec],[self.rec['id']])[0]
            self.click(mid,off);self.click(mid,on)
            self.assert_same(mid)
            self.assertEqual(self.store.bulk_candidates(self.cid,self.cid),[])

    def test_late_edit_repairs_latest_selection_without_new_message(self):
        self.add(1)
        for mode in ('hybrid','inline'):
            with self.subTest(mode=mode):
                self.store.clear_bulk(self.cid,self.cid)
                mid=self.open_mode(mode)
                entered=threading.Event();release=threading.Event();errors=[]
                original=self.tg.call;first=[True]
                other=self.store.transaction_by_key(self.cid,'extra:0')
                def blocked(method,p=None,timeout=5):
                    if method in ('editMessageText','editMessageReplyMarkup') and first[0]:
                        first[0]=False;entered.set();release.wait(5)
                    return original(method,p,timeout)
                rows=ui.operation_caption_rows([self.rec,other])
                def slow():
                    try:self.click(mid,rows[0][2])
                    except Exception as exc:errors.append(exc)
                self.tg.calls.clear()
                with patch.object(self.tg,'call',side_effect=blocked):
                    worker=threading.Thread(target=slow);worker.start()
                    try:
                        self.assertTrue(entered.wait(2))
                        self.click(mid,rows[1][2])
                        self.assertTrue(worker.is_alive())
                        self.assertIn('Выбранные (2)',str(self.markup(mid)))
                    finally:release.set();worker.join(5)
                self.assertFalse(worker.is_alive());self.assertFalse(errors)
                self.assert_same(mid)
                self.assertEqual(set(self.store.bulk_candidates(self.cid,self.cid)),{self.rec['id'],other['id']})
                self.assertIn('Выбранные (2)',str(self.markup(mid)))

    def test_confirm_delete_stays_on_same_message(self):
        self.add(1)
        mid=self.open_mode('inline')
        _,_,off=ui.operation_caption_rows([self.rec])[0]
        self.tg.calls.clear()
        self.click(mid,off)
        self.click(mid,'🗑 Выбранные (1)')
        self.click(mid,'✅ Удалить выбранное')
        self.assert_same(mid)
        self.assertEqual(self.store.panel(self.cid)['view_screen'],'operations')
        self.assertIsNone(self.store.transaction_by_uid(self.cid,self.rec['uid']))
        self.assertIsNotNone(self.store.transaction_by_key(self.cid,'extra:0'))

    def test_lower_new_mode_keeps_existing_behavior(self):
        mid=self.open_mode('lower')
        self.assertNotEqual(bot.render(self.cid),mid)

    def test_deleted_message_recreated(self):
        mid=self.open_mode('inline')
        self.tg.messages.pop((self.cid,mid))
        self.assertNotEqual(bot.render(self.cid),mid)

    def test_other_screen_keeps_new_window_mode(self):
        mid=self.open_mode('inline')
        self.assertNotEqual(bot.set_screen(self.cid,'month'),mid)


if __name__=='__main__':unittest.main()
