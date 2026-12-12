import unittest
from unittest.mock import patch
import bot,ui,reminder_bridge as rem
from panel_ui import PanelUI,KEYBOARD_PHRASES
import test_cleanup_2746 as previous

class Release2764(previous.Cleanup):
    def test_cancel_lower_and_reject_stale_draft(self):
        prompt=self.draft();self.message('🏠 Сегодня')
        self.assertIsNone(self.store.state(self.cid,self.cid))
        self.assertNotIn((self.cid,prompt),self.tg.messages)
        self.message(self.edit(),43)
        self.assertEqual(self.store.transaction_by_key(self.cid,'original')['amount_minor'],-10000)
    def test_cancel_after_restart(self):
        prompt=self.draft();self.assertEqual(self.store.edit_prompt_id(self.cid,self.cid),prompt)
        with patch.object(bot,'_EDIT_PROMPTS',{}):self.message('📅 Календарь')
        self.assertIsNone(self.store.edit_prompt_id(self.cid,self.cid))
        self.assertNotIn((self.cid,prompt),self.tg.messages)
    def test_cancel_inline_day_and_no_duplicate_nav(self):
        self.store.set_interface(self.cid,'inline_days',1,'finance')
        self.store.set_interface(self.cid,'window_mode','same','finance')
        mid=bot.render(self.cid);p=self.store.panel(self.cid)
        inline=self.tg.messages[self.cid,mid]['reply_markup']['inline_keyboard']
        self.assertEqual([b['text'] for b in inline[-1]],['◀️ День','🏠 Сегодня','День ▶️'])
        dock=self.tg.messages[self.cid,p['inline_message_id']]['reply_markup']['keyboard']
        self.assertFalse(set(b['text'] for r in dock for b in r)&{'◀️ День','🏠 Сегодня','День ▶️'})
        prompt=self.draft();bot.handle_callback({'id':'cb','from':{'id':self.cid},'message':{'message_id':mid,'chat':{'id':self.cid,'type':'private'}},'data':inline[-1][0]['callback_data']})
        self.assertIsNone(self.store.state(self.cid,self.cid));self.assertNotIn((self.cid,prompt),self.tg.messages)
        self.assertEqual(self.store.panel(self.cid)['view_date'],'2026-11-27')
    def test_footer_all_modes_and_switch(self):
        for mode in ('lower','hybrid','inline'):
            self.store.set_interface(self.cid,'interface_mode',mode,'finance')
            self.store.set_interface(self.cid,'window_mode','same','finance')
            mid=bot.panel_write(self.cid,'A',ui.keyboard([['🏠 Сегодня','📅 Календарь']]))
            first=self.tg.messages[self.cid,mid]['text']
            self.assertTrue(any(first.endswith('<i>'+p+'</i>') for p in KEYBOARD_PHRASES))
            self.assertEqual(bot.panel_write(self.cid,'A',ui.keyboard([['🏠 Сегодня','📅 Календарь']])),mid)
            self.assertNotEqual(self.tg.messages[self.cid,mid]['text'],first)
            if mode!='inline':self.assertEqual(self.tg.messages[self.cid,self.store.panel(self.cid)['inline_message_id']]['text'],'⌨️')
        self.store.set_operation_display(self.cid,'spiritual_words',0)
        self.assertEqual(bot.panel_write(self.cid,'A',ui.keyboard([['🏠 Сегодня']])),mid)
        self.assertEqual(self.tg.messages[self.cid,mid]['text'],'A')
    def test_new_lower_combines_keyboard_with_main_window(self):
        self.store.set_interface(self.cid,'window_mode','new','finance')
        k=ui.keyboard([['🏠 Сегодня']]);mid=bot.panel_write(self.cid,'A',k)
        self.assertEqual(self.store.panel(self.cid)['inline_message_id'],mid)
        self.assertEqual(len(self.tg.messages),1)
        self.assertTrue(self.tg.messages[self.cid,mid]['text'].startswith('A\n\n<i>'))
        new=bot.panel_write(self.cid,'B',k)
        self.assertNotEqual(new,mid);self.assertEqual(len(self.tg.messages),1)
        self.store.set_interface(self.cid,'window_mode','same','finance')
        new=bot.panel_write(self.cid,'C',k)
        self.assertNotEqual(self.store.panel(self.cid)['inline_message_id'],new)
        self.assertEqual(bot.panel_write(self.cid,'D',k),new)
        self.assertEqual(len(self.tg.messages),2)
    def test_other_keyboard_modes_unchanged(self):
        k=ui.keyboard([['◀️ День','📅 Календарь','День ▶️'],['🏠 Сегодня']])
        for mode in ('hybrid','inline'):
            self.assertEqual(rem.layout(k,mode,inline_days=True),rem.layout(k,mode))
        self.assertEqual(rem.layout(k,'lower',inline_days=False)[1],None)

if __name__=='__main__':unittest.main()
