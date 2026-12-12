import unittest
from unittest.mock import patch,Mock
import test_interface_2751 as previous
import bot,ui,reminder_bridge as rem

class Defaults(previous.Interface):
    def test_independent_modules(self):
        c=self.c
        for screen,module in [('day','finance'),('forward_home','forward'),('reminder','reminder')]:
            self.s.update_panel(c,view_screen=screen);p=self.s.panel(c)
            self.assertEqual((p['interface_module'],p['interface_mode'],p['window_mode']),(module,'lower','new'))
        self.s.set_interface(c,'interface_mode','hybrid');self.s.set_interface(c,'window_mode','same')
        self.s.update_panel(c,view_screen='forward_home');self.s.set_interface(c,'interface_mode','inline')
        self.s.update_panel(c,view_screen='day');self.assertEqual(self.s.panel(c)['interface_mode'],'lower')
        self.s.update_panel(c,view_screen='reminder');self.assertEqual(self.s.panel(c)['window_mode'],'same')
        self.s.set_interface_target(c,'forward');self.s.update_panel(c,view_screen='interface_module');self.assertEqual(self.s.panel(c)['interface_mode'],'inline')
        self.assertEqual(self.s.panel(c)['window_mode'],'new')
    def test_new_window_default(self):
        c=self.c;k=ui.keyboard([['🏠 Сегодня']]);one=bot.panel_write(c,'A',k);two=bot.panel_write(c,'B',k)
        self.assertNotEqual(one,two);self.assertNotIn((c,one),self.tg.messages)
    def test_ping(self):
        self.assertEqual(rem.KEEPALIVE_SECONDS,360)
        with patch.object(rem,'URL','https://example.invalid'),patch.object(rem.urllib.request,'urlopen') as call:
            call.return_value.__enter__.return_value.status=200
            call.return_value.__enter__.return_value.read.return_value=b'{"ready":true,"mega_ready":true,"scheduler_ready":true,"version":"2.7.53"}'
            self.assertEqual(rem.ping_once(),{"http":200,"ready":True,"mega":True,"scheduler":True,"version":"2.7.53"});call.assert_called_once_with('https://example.invalid/healthz',timeout=8)

import test_reminder_2744 as integration
import sqlite3
from contextlib import closing
class LowerBridge(integration.Bridge):
    def test_direct_toggle_from_lower(self):
        self.press(rem.REMINDERS,101)
        panel=self.store.panel(integration.CID);first=panel['message_id']
        self.press('⏰ +добавить⏰',102);self.press('1000 Проверить насос',103)
        self.assertNotEqual(first,self.store.panel(integration.CID)['message_id'])
        path=self.root/'reminders'/f'chat_{integration.CID}.sqlite3'
        with closing(sqlite3.connect(path)) as db:
            self.press('⏰ ⬜ Выключено',104)
            self.assertEqual(db.execute('SELECT enabled FROM reminders').fetchone()[0],1)
            self.press('⏰ ✅ Включено',105)
            self.assertEqual(db.execute('SELECT enabled FROM reminders').fetchone()[0],0)
        self.assertEqual(self.store.message_transactions(integration.CID,f'tg:{integration.CID}:103'),[])

if __name__=='__main__':unittest.main()
