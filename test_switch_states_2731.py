import tempfile,unittest
from unittest.mock import patch
from contextlib import ExitStack
import bot,ui,google_menu as gm,google_technical as tech,forwarding_ui as fu,forwarding_handlers as fh
from storage import Storage
from forwarding_sql import ForwardStore
from peer_keepalive import PeerKeepalive


def caps(view):return [b['text'] for row in view[1]['keyboard'] for b in row]

class SwitchStates(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        self.s=Storage(tmp.name);self.cid=813311;self.rules=ForwardStore(self.s.root,self.cid)
        self.peer=PeerKeepalive(self.rules,self.cid)
        self.stack=ExitStack();self.addCleanup(self.stack.close)
        for name,value in [('STORE',self.s),('OWNER_ID',self.cid),('PEER',self.peer)]:self.stack.enter_context(patch.object(bot,name,value))
        for name,value in [('tenant_rules',self.rules),('system_routes',self.rules),('chat_rules',self.rules),('render',True)]:self.stack.enter_context(patch.object(bot,name,return_value=value))
        self.stack.enter_context(patch.object(bot.MEGA,'mark_dirty'))
        self.stack.enter_context(patch.object(self.peer,'start'))
        self.s.update_panel(self.cid,view_date='2026-11-26',currency='ARS')
    def screen(self,name,**fields):self.s.update_panel(self.cid,view_screen=name,**fields)
    def press(self,txt):
        self.assertTrue(bot._routing_control(txt))
        self.assertTrue(bot.handle_menu(self.cid,self.cid,txt))
    def test_google_three_switches(self):
        self.screen('google_modes')
        for n in (1,2,3):
            label=f'Режим {n}' if n!=3 else 'Режим 3 · TECH'
            on=gm.mode_enabled(bot,self.cid,n);old=ui.switch_caption(label,on)
            self.assertIn(old,caps(gm.view(bot,self.cid,'google_modes')))
            self.press(old);self.assertEqual(gm.mode_enabled(bot,self.cid,n),not on)
            self.assertIn(ui.switch_caption(label,not on),caps(gm.view(bot,self.cid,'google_modes')))
            self.press(old);self.assertEqual(gm.mode_enabled(bot,self.cid,n),not on)
            self.press(ui.switch_caption(label,not on));self.assertEqual(gm.mode_enabled(bot,self.cid,n),on)
    def test_technical_same_setting(self):
        self.screen('google_technical');self.assertFalse(tech.enabled(bot,self.cid))
        for on in (False,True):
            cap=ui.switch_caption('Тех. Google',on);self.assertIn(cap,caps(tech.view(bot,self.cid,'google_technical')))
            self.press(cap);self.assertEqual(gm.mode_enabled(bot,self.cid,3),not on)
    def test_peer_status_and_repeat(self):
        self.screen('peer_settings');self.peer.configure('peer_enabled','0')
        for on in (False,True):
            cap=ui.switch_caption('Пинг',on);self.assertIn(cap,caps(ui.peer_settings_view(self.peer)))
            self.press(cap);self.press(cap);self.assertEqual(self.peer.settings()['enabled'],not on)
        self.screen('day');self.press(ui.switch_caption('Пинг',False));self.assertFalse(self.peer.settings()['enabled'])
    def test_reserve_and_running(self):
        self.screen('reserve')
        for on in (False,True):
            cap='✅ Включено' if on else '⬜ Выключено';self.assertIn(cap,caps(ui.reserve_view(self.s,self.cid,'ARS')))
            self.press(cap);self.press(cap);self.assertEqual(self.s.reserve(self.cid,'ARS')['enabled'],not on)
        self.screen('running',running_reserve=0)
        for on in (False,True):
            cap=ui.switch_caption('Показать резерв',on);self.assertIn(cap,caps(ui.running_view(self.s,self.cid,'2026-11-26','ARS',with_reserve=on)))
            self.press(cap);self.press(cap);self.assertEqual(bool(self.s.panel(self.cid)['running_reserve']),not on)
    def test_currency_choices(self):
        self.screen('currency_mode')
        for label,mode in ui.CURRENCY_CHOICES.items():
            self.press(ui.selected_caption(label,False))
            options=caps(ui.currency_mode_view(self.s,self.cid,'ARS'))
            self.assertEqual([x for x in options if x.startswith('✅ ')],[ui.selected_caption(label,True)])
            self.assertEqual(self.s.currency_view_mode(self.cid,'ARS','inherit'),mode)
    def test_peer_units(self):
        self.screen('peer_interval')
        for label,value in ui.PEER_UNITS.items():
            self.press(ui.selected_caption(label,False));self.assertEqual(self.s.panel(self.cid)['peer_unit'],value)
            options=caps(ui.peer_interval_view('',value))
            self.assertIn(ui.selected_caption(label,True),options)
            self.assertEqual(sum(c.startswith('✅ ') and c!='✅ Сохранить интервал' for c in options),1)
    def test_forward_pair_mixed_state_and_idempotent(self):
        a,b=-101,-102
        for c in (a,b):self.rules.catalog_seen(c,str(c),'group')
        self.screen('forward_pair',fwd_source=a,fwd_target=b)
        def press(cap):
            self.assertTrue(fh.is_forward_caption(cap));self.assertTrue(bot._routing_control(cap));self.assertTrue(fh.handle_forward_menu(bot,self.cid,self.cid,cap))
        cap=ui.switch_caption('Пересылка A→Б',False);self.assertIn(cap,caps(fu.pair_view(self.rules,a,b)));press(cap);press(cap)
        self.assertTrue(self.rules.get_route(a,b)['normal_enabled']);self.assertFalse(self.rules.get_route(b,a)['normal_enabled']);self.assertIn(fu.PAIR_PARTIAL,caps(fu.pair_view(self.rules,a,b)))
        press(fu.PAIR_PARTIAL);self.assertIn(ui.switch_caption('Оба направления',True),caps(fu.pair_view(self.rules,a,b)))
        for label,src,dst in [('Финансы A→Б',a,b),('Финансы Б→A',b,a)]:
            press(ui.switch_caption(label,False));self.assertTrue(self.rules.get_route(src,dst)['finance_enabled']);self.assertIn(ui.switch_caption(label,True),caps(fu.pair_view(self.rules,a,b)))
            press(ui.switch_caption(label,True));self.assertFalse(self.rules.get_route(src,dst)['finance_enabled'])
        press(ui.switch_caption('Оба направления',True));self.assertFalse(self.rules.get_route(a,b)['normal_enabled']);self.assertFalse(self.rules.get_route(b,a)['normal_enabled'])
    def test_chat_finance_choices(self):
        a=-101;self.rules.catalog_seen(a,'group','group');self.screen('finance_chat',fwd_source=a)
        for label,mode in fu.FINANCE_CHOICES.items():
            cap=ui.selected_caption(label,False)
            self.assertTrue(fh.is_forward_caption(cap));self.assertTrue(fh.handle_forward_menu(bot,self.cid,self.cid,cap));self.assertEqual(self.rules.finance_mode(a),mode)
            self.assertEqual([x for x in caps(fu.finance_detail(self.rules,a)) if x.startswith('✅ ')],[ui.selected_caption(label,True)])
    def test_single_line_status_unchanged(self):
        self.screen('operation_style',operation_single_line=0)
        for on in (False,True):
            cap=ui.OP_SINGLE_ON if on else ui.OP_SINGLE_OFF;self.assertIn(cap,caps(ui.operation_style_view(4,on)))
            self.press(cap);self.press(cap);self.assertEqual(bool(self.s.panel(self.cid)['operation_single_line']),not on)

if __name__=='__main__':unittest.main()
