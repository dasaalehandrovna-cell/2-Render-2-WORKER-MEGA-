import unittest,threading
from unittest.mock import patch
import bot,ui,reminder_bridge as rem
from test_interface_2751 import Interface

class Architecture(Interface):
    def test_single_panel_read(self):
        with patch.object(self.s,'panel',wraps=self.s.panel) as query:
            bot.panel_write(self.c,'test',ui.keyboard([['🏠 Сегодня']]))
            self.assertEqual(query.call_count,1)
    def test_outdated_remote_menu_not_published(self):
        c=self.c;self.s.update_panel(c,view_screen='reminder')
        generation=bot.PANEL_UI.begin(self.s,c)
        bot.panel_write(c,'new',ui.keyboard([['🏠 Сегодня']]))
        payload={'method':'send_message','params':{'chat_id':c,'text':'old','reply_markup':{'inline_keyboard':[[{'text':'open','callback_data':'rem:list'}]]}}}
        calls=len(self.tg.calls);self.assertTrue(rem.effect(bot,payload,interactive=True,generation=generation));self.assertEqual(len(self.tg.calls),calls)
    def test_new_window_stale_send_removed(self):
        c=self.c;self.s.set_interface(c,'window_mode','new');k=ui.keyboard([['🏠 Сегодня']]);bot.panel_write(c,'start',k)
        entered=threading.Event();release=threading.Event();original=self.tg.call
        def blocked(method,params=None,timeout=5):
            if method=='sendMessage' and params.get('text','').split('\n\n<i>')[0]=='old':entered.set();release.wait(2)
            return original(method,params,timeout)
        self.tg.call=blocked
        worker=threading.Thread(target=bot.panel_write,args=(c,'old',k));worker.start()
        try:self.assertTrue(entered.wait(1));bot.panel_write(c,'latest',k)
        finally:release.set();worker.join(3)
        mid=self.s.panel(c)['message_id'];self.assertTrue(self.tg.messages[c,mid]['text'].startswith('latest\n\n<i>'))
        self.assertNotIn('old',[m.get('text','').split('\n\n<i>')[0] for m in self.tg.messages.values()])

if __name__=='__main__':unittest.main()
