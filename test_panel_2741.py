import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path
from panel_ui import PanelUI
from storage import Storage
from test_panel_2722 import TG
import bot, ui


class Timer:
    instances=[]
    def __init__(self, seconds, callback):
        self.seconds=seconds; self.callback=callback; self.cancelled=False
        self.instances.append(self)
    def start(self): pass
    def cancel(self): self.cancelled=True
    def fire(self): self.callback()  # also exercise callbacks racing cancellation


class QuietPanel(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory();self.addCleanup(t.cleanup)
        self.store=Storage(Path(t.name));self.tg=TG();self.controller=PanelUI();self.cid=54321
        for name,value in [('STORE',self.store),('TG',self.tg),('PANEL_UI',self.controller),('KEEP_KEYBOARD_MESSAGE',False)]:
            p=patch.object(bot,name,value);p.start();self.addCleanup(p.stop)
        self.store.set_interface(self.cid,'window_mode','same')
        self.kb=ui.keyboard([['🏠 Сегодня']])
        Timer.instances.clear()
        p=patch('panel_ui.threading.Timer',Timer);p.start();self.addCleanup(p.stop)
    def write(self,text='A',**kw):return bot.panel_write(self.cid,text,self.kb,**kw)
    def methods(self):return [m for m,p in self.tg.calls]
    def test_carrier_deleted_only_after_panel_and_not_resent(self):
        # Telegram rejects invisible-only text; require a visible carrier.
        original=self.tg.call
        def strict(method,params=None,timeout=5):
            if method=='sendMessage' and not (params.get('text','').replace('⠀','').strip()):
                raise bot.TelegramError('Bad Request: text must be non-empty',400)
            return original(method,params,timeout)
        self.tg.call=strict
        mid=self.write();self.assertEqual(self.methods(),['sendMessage','sendMessage','deleteMessage'])
        self.assertEqual(self.tg.calls[0][1]['text'],'⌨️')
        self.assertEqual(self.tg.calls[-1][1]['message_id'],mid-1)
        self.assertEqual(list(self.tg.messages),[(self.cid,mid)])
        self.assertIsNone(self.store.panel(self.cid)['inline_message_id'])
        self.tg.calls.clear();self.assertEqual(self.write('B'),mid)
        self.assertEqual(self.methods(),['editMessageText'])
    def test_failed_panel_preserves_carrier_until_success(self):
        old=self.write();self.kb=ui.keyboard([['📅 Календарь']]);self.tg.calls.clear()
        self.tg.error=('editMessageText','Network timeout');self.assertEqual(self.write('B'),old)
        self.assertEqual(self.methods(),['sendMessage','editMessageText'])
        dock=self.store.panel(self.cid)['inline_message_id'];self.assertIn((self.cid,dock),self.tg.messages)
        self.tg.calls.clear();self.assertEqual(self.write('B'),old)
        self.assertEqual(self.methods(),['editMessageText','deleteMessage']);self.assertEqual(list(self.tg.messages),[(self.cid,old)])
    def test_failed_carrier_delete_retries_without_resending(self):
        self.tg.error=('deleteMessage','Network timeout');mid=self.write()
        self.assertIsNotNone(self.store.panel(self.cid)['inline_message_id'])
        self.tg.calls.clear();self.write('B');self.assertEqual(self.methods(),['editMessageText','deleteMessage'])
        self.assertEqual(list(self.tg.messages),[(self.cid,mid)])
    def test_bump_sends_new_before_deleting_old(self):
        old=self.write();self.tg.calls.clear();new=self.write('B',bump=True)
        self.assertGreater(new,old);self.assertEqual(self.methods(),['sendMessage','deleteMessage'])
        self.assertEqual(self.tg.calls[-1][1]['message_id'],old);self.assertEqual(list(self.tg.messages),[(self.cid,new)])
        self.tg.calls.clear();self.tg.error=('sendMessage','Network timeout');self.assertEqual(self.write('C',bump=True),new)
        self.assertEqual(list(self.tg.messages),[(self.cid,new)])
    def test_quiet_timer_replaced_and_manual_navigation_cancels(self):
        p=self.controller;seen=[];g=p.begin(self.store,self.cid)
        p.after_quiet(self.store,self.cid,g,3,seen.append);first=Timer.instances[-1]
        g=p.begin(self.store,self.cid);p.after_quiet(self.store,self.cid,g,3,seen.append);second=Timer.instances[-1]
        self.assertTrue(first.cancelled);first.fire();self.assertEqual(seen,[])
        second.fire();self.assertEqual(seen,[g+1]);second.fire();self.assertEqual(len(seen),1)
        g=p.begin(self.store,self.cid);p.after_quiet(self.store,self.cid,g,3,seen.append);third=Timer.instances[-1]
        self.write('menu');self.assertTrue(third.cancelled);third.fire();self.assertEqual(len(seen),1)
    def test_chat_timers_independent(self):
        p=self.controller;seen=[]
        for cid in (self.cid,self.cid+1):
            g=p.begin(self.store,cid);p.after_quiet(self.store,cid,g,3,lambda token,cid=cid:seen.append(cid))
        self.write('menu');Timer.instances[0].fire();Timer.instances[1].fire();self.assertEqual(seen,[self.cid+1])
    def test_real_render_explicit_new_window_no_quiet_timer(self):
        self.store.update_panel(self.cid,view_screen='day',currency='ARS')
        self.store.set_interface(self.cid,'window_mode','new')
        from unittest.mock import Mock
        rules=Mock();rules.finance_mode.return_value='visible'
        with patch.object(bot,'chat_rules',return_value=rules),patch.object(bot,'chat_owner',return_value=self.cid):
            old=bot.render(self.cid,bump_after=True);new=bot.render(self.cid,bump_after=True)
            self.assertGreater(new,old);self.assertFalse(Timer.instances)
    def test_start_refresh_reinstalls_keyboard(self):
        mid=self.write();self.tg.calls.clear();self.controller.refresh(self.store,self.cid);self.assertEqual(self.write(),mid)
        self.assertEqual(self.methods(),['sendMessage','editMessageText','deleteMessage'])

if __name__=='__main__':unittest.main()
