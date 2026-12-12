import tempfile,unittest
from unittest.mock import patch
from storage import Storage
from panel_ui import PanelUI
from test_panel_2722 import TG
import bot,ui,reminder_bridge as rem

class Interface(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup);self.s=Storage(tmp.name);self.tg=TG();self.c=1234
        for n,v in [('STORE',self.s),('TG',self.tg),('PANEL_UI',PanelUI()),('KEEP_KEYBOARD_MESSAGE',True)]:
            p=patch.object(bot,n,v);p.start();self.addCleanup(p.stop)
    def test_three_modes_and_window(self):
        c=self.c;self.s.set_interface(c,'window_mode','same');k=ui.keyboard([['🏠 Сегодня','📅 Календарь']]);mid=bot.panel_write(c,'A',k)
        self.s.set_interface(c,'interface_mode','hybrid');self.assertEqual(bot.panel_write(c,'B',k),mid)
        self.assertTrue(self.tg.messages[c,mid]['reply_markup']['inline_keyboard']);self.assertTrue(self.s.panel(c)['inline_message_id'])
        self.s.set_interface(c,'interface_mode','inline');self.assertEqual(bot.panel_write(c,'C',k),mid);self.assertIsNone(self.s.panel(c)['inline_message_id'])
        self.s.set_interface(c,'interface_mode','lower');bot.panel_write(c,'D',k);self.assertEqual(self.tg.messages[c,mid]['reply_markup']['inline_keyboard'],[])
        self.s.set_interface(c,'window_mode','new');new=bot.panel_write(c,'E',k);self.assertNotEqual(new,mid);self.assertNotIn((c,mid),self.tg.messages)
        self.s.set_interface(c,'window_mode','same');editable=bot.panel_write(c,'F',k)
        self.assertNotEqual(editable,new);self.assertEqual(bot.panel_write(c,'G',k),editable)
    def test_reminder_menu_shares_panel_delivery_separate(self):
        c=self.c;self.s.update_panel(c,view_screen='reminder');self.s.set_interface(c,'interface_mode','hybrid');self.s.set_interface(c,'window_mode','same');mid=bot.panel_write(c,'menu',ui.keyboard([[rem.HOME]]))
        p={'method':'send_message','params':{'chat_id':c,'text':'<reminder>','reply_markup':{'inline_keyboard':[[{'text':'30 мин','callback_data':'rem:intset:abc:30'}]]}}}
        self.assertEqual(rem.effect(bot,p)['message_id'],mid);self.assertIn('&lt;reminder&gt;',self.tg.messages[c,mid]['text'])
        self.assertIsNone(self.s.interface_action(c,rem.button_key('⏰ 30 мин')))
        self.assertIn('rem:intset:abc:30',str(self.tg.messages[c,mid]['reply_markup']))
        dock=self.s.panel(c)['inline_message_id'];self.assertNotIn('⏰ 30 мин',str(self.tg.messages[c,dock]))
        p['params']['reply_markup']['inline_keyboard'][0][0]['callback_data']='rd:1:abc:d';self.assertNotEqual(rem.effect(bot,p)['message_id'],mid)
        self.assertEqual(self.s.panel(c)['message_id'],mid)
    def test_inline_routes_to_existing_handlers(self):
        c=self.c;self.s.set_interface(c,'interface_mode','hybrid');mid=bot.panel_write(c,'A',ui.keyboard([['📅 Календарь']]))
        cb={'id':'cb','from':{'id':c},'message':{'message_id':mid,'chat':{'id':c,'type':'private'}},'data':'n:calendar'}
        with patch.object(bot,'can_manage',return_value=True),patch.object(bot,'handle_menu') as handler,patch.object(bot,'OWNER_ID',0):
            with patch.object(self.s,'interface_action',wraps=self.s.interface_action) as lookup:
                bot.handle_callback(cb);handler.assert_not_called();lookup.assert_not_called()
            self.assertEqual(self.s.panel(c)['view_screen'],'calendar')
            cb['message']['message_id']=mid-1;bot.handle_callback(cb);self.assertEqual(self.s.panel(c)['view_screen'],'calendar')
    def test_failed_publication_keeps_mapping(self):
        c=self.c;self.s.set_interface(c,'window_mode','same');self.s.set_interface(c,'interface_mode','hybrid');bot.panel_write(c,'A',ui.keyboard([['A']]))
        self.tg.error=('editMessageText','Network timeout');bot.panel_write(c,'B',ui.keyboard([['B']]))
        self.assertEqual(self.s.interface_action(c,rem.button_key('A')),'nav:A');self.assertIsNone(self.s.interface_action(c,rem.button_key('B')))
if __name__=='__main__':unittest.main()
