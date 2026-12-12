import unittest
from unittest.mock import patch
import bot,mini_app
from test_unified_owner_27703 import Unified,CopyTG
from forwarding_sql import ForwardEngine

class UnifiedWeb(Unified):
    def api(self,uid,action,**kw):
        return mini_app.data(bot,uid,dict(action=action,chat=uid,day=bot.today(),currency='ARS',**kw))
    def test_web_scope_toggle_and_signed_form(self):
        self.assertFalse(self.api(self.b,'chats')['owner_scope']['shared'])
        f=self.api(self.b,'form_begin',kind='edit')
        self.api(self.b,'owner_scope_set',enabled=True,expected=str(self.b))
        self.assertEqual(self.api(self.b,'chats')['owner_scope']['id'],str(self.a))
        self.assertEqual(self.s.finance_id(self.b),self.a)
        with self.assertRaises(ValueError):self.api(self.b,'day',business_scope=str(self.b))
        with self.assertRaises(ValueError):self.api(self.b,'create',amount='10',note='old',request_id='c'*32,form_ticket=f['form_ticket'],form_expires=f['expires'])
        self.api(self.b,'timer',key='edit',seconds=42,business_scope=str(self.a));self.assertEqual(self.s.timers(self.a)['edit'],42)
        f=self.api(self.b,'form_begin',kind='edit')
        engine=ForwardEngine(self.r,self.s,self.tg)
        def schedule(msg,tx,day,routes=None,**kw):
            for r in routes or []:engine.deliver(msg,r,tx,day)
        with patch.object(bot,'chat_engine',return_value=engine),patch.object(engine,'schedule',side_effect=schedule):
            for _ in range(2):self.api(self.b,'create',amount='-100',note='web',request_id='b'*32,form_ticket=f['form_ticket'],form_expires=f['expires'],business_scope=str(self.a))
        self.assertEqual(self.api(self.a,'day')['summary']['chat_balance'],'-100')
        self.assertEqual(self.api(self.b,'day')['summary']['chat_balance'],'-100')
        self.assertEqual(self.raw.day_operation_count(self.a,bot.today(),'ARS'),1)
        self.assertEqual(self.raw.day_operation_count(self.b,bot.today(),'ARS'),0)
        self.assertEqual(len([p for m,p in self.tg.calls if m=='copyMessage' and p['chat_id']==self.a]),1)
        self.api(self.b,'owner_scope_set',enabled=False,expected=str(self.a))
        self.assertEqual(self.api(self.b,'day')['count'],0)
    def test_web_owner_revoke(self):
        self.enable();self.assertTrue(self.api(self.b,'settings')['owner'])
        f=self.api(self.a,'form_begin',kind='forward')
        self.api(self.a,'forward_owner_set',owner=str(self.c),expected=str(self.b),form_ticket=f['form_ticket'],form_expires=f['expires'])
        self.assertFalse(self.api(self.b,'chats')['owner_scope']['available'])
        self.assertEqual(self.s.finance_id(self.b),self.b)
        with self.assertRaises(PermissionError):self.api(self.b,'owner_scope_set',enabled=True,expected=str(self.b))
        with self.assertRaises(PermissionError):self.api(self.b,'memory')
    def test_group_switch_forbidden(self):
        with self.assertRaises(PermissionError):mini_app.data(bot,self.b,{'action':'owner_scope_set','chat':self.g,'enabled':True,'expected':str(self.g)})
    def test_web_google_shared_modes(self):
        self.enable();self.api(self.b,'google_mode',mode=2,enabled=False)
        self.assertEqual(self.r.get_setting(self.a,'google_mode_2_enabled'),'0')
    def test_design_routes(self):
        self.assertIn('owner-scope',mini_app.HTML)
        self.assertIn("['reports','▤ Отчёты']",mini_app.JS)
        self.assertIn("['modules','▦ Модули']",mini_app.JS)
        for k in ('reserve','forward','reminder','google','finance_chats','business_modes','currencies'):
            self.assertIn(k,mini_app.JS)
