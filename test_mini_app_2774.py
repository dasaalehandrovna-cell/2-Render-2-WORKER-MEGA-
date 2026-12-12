import unittest, tempfile, time
from unittest.mock import patch, Mock
from types import SimpleNamespace
from storage import Storage
from finance_parser import Transaction
from forwarding_sql import ForwardStore
from panel_ui import PanelUI
from test_panel_2722 import TG
import bot, mini_app

class SharedMenu(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory();self.addCleanup(t.cleanup);self.s=Storage(t.name);self.uid=1234;self.tg=TG();self.rules=ForwardStore(t.name,self.uid)
        self.rules.account_started=lambda:True;self.rules.known_chats=lambda:[]
        for name,value in [('STORE',self.s),('TG',self.tg),('PANEL_UI',PanelUI()),('BOT_TOKEN','test-token'),('OWNER_ID',0),('MEGA',Mock()),('tenant_rules',lambda uid:self.rules),('chat_rules',lambda cid,**kw:self.rules),('chat_owner',lambda cid:self.uid if cid==self.uid else None),('system_routes',lambda:self.rules),('RESTORE_BUSY',set())]:
            q=patch.object(bot,name,value);q.start();self.addCleanup(q.stop)
        self.s.add_transaction(self.uid,'a','2026-12-07',Transaction(-100,'ARS','old',False),1)
    def api(self,action,**kw):return mini_app.data(bot,self.uid,{'action':action,'day':'2026-12-07','currency':'ARS',**kw})
    def click(self,d,label):return self.api('menu_click',fingerprint=d['fingerprint'],ticket=d['ticket'],expires=d['expires'],label=label)
    def value(self,d,value):return self.api('menu_input',fingerprint=d['fingerprint'],ticket=d['ticket'],expires=d['expires'],value=value)
    def labels(self,d):return [b['label'] for row in d['rows'] for b in row]
    def test_shared_settings_and_no_telegram(self):
        d=self.api('menu_open',screen='settings');self.assertIn('настройки',d['text'].lower());self.assertEqual(self.tg.calls,[])
        import ui
        x=self.click(d,ui.INTERFACE_HOME);self.assertEqual(x['screen'],'interface')
        x=self.click(x,'🎛 Финансы') if '🎛 Финансы' in self.labels(x) else self.click(x,next(k for k in self.labels(x) if 'финансов' in k.lower()))
        self.assertEqual(x['screen'],'interface_module');self.assertEqual(self.tg.calls,[])
        self.assertTrue(self.s.panel(self.uid)['web_menu_active'])
    def test_currency_creation_and_scope(self):
        d=self.api('menu_open',screen='currencies');x=self.click(d,'➕ Другая валюта');self.assertEqual(x['input'],'currency_add')
        x=self.value(x,'EUR');self.assertIn('EUR',self.s.currencies(self.uid));self.assertEqual(x['currency'],'EUR');self.assertEqual(self.s.day_operation_count(self.uid,'2026-12-07','ARS'),1)
    def test_tampered_stale_and_unseen(self):
        d=self.api('menu_open',screen='day')
        with self.assertRaises(ValueError):self.click(d,'✅ Удалить запись')
        d=self.api('menu_read')
        x=self.api('menu_click',fingerprint=d['fingerprint'],ticket='bad',expires=d['expires'],label='🏠 Сегодня');self.assertIn('истекло',x['notice'])
        self.api('menu_open',screen='settings');x=self.click(d,'🏠 Сегодня');self.assertIn('изменилось',x['notice']);self.assertEqual(self.s.panel(self.uid)['view_screen'],'settings')
        with self.assertRaises(PermissionError):self.api('menu_open',screen='mega_home')
        with self.assertRaises(PermissionError):self.api('menu_open',screen='settings',chat=5678)
    def test_expired_input_never_finance(self):
        d=self.api('menu_open',screen='currencies');x=self.click(d,'➕ Другая валюта')
        with patch('mini_app.time.time',return_value=x['expires']+2):
            result=self.value(x,'7777');self.assertIn('истекло',result.get('notice',''))
        self.assertEqual(self.s.day_operation_count(self.uid,'2026-12-07','ARS'),1)
    def test_telegram_takes_back_control(self):
        d=self.api('menu_open',screen='settings')
        self.s.update_panel(self.uid,message_id=50)
        self.tg.messages[self.uid,50]={'text':'old'}
        bot.handle_callback({'id':'cb','from':{'id':self.uid},'message':{'message_id':50,'chat':{'id':self.uid,'type':'private'}},'data':'n:today'})
        self.assertEqual(self.s.panel(self.uid)['web_menu_active'],0)
        with self.assertRaises(ValueError):self.click(d,'🏠 Сегодня')
    def test_replay_rejected(self):
        d=self.api('menu_open',screen='settings');import ui
        self.click(d,ui.INTERFACE_HOME)
        x=self.click(d,ui.INTERFACE_HOME);self.assertIn('изменилось',x['notice'])
    def test_category_delete_confirm_keeps_ledger(self):
        cat=self.s.save_category_details(self.uid,'ARS','Test','',None)
        self.api('menu_open',screen='articles_report');self.s.update_panel(self.uid,view_screen='category',category_id=cat)
        d=self.api('menu_read');x=self.click(d,'🗑 Удалить статью');self.assertEqual(x['screen'],'confirm')
        self.click(x,'✅ Удалить статью');self.assertIsNone(self.s.category(self.uid,cat,'ARS'));self.assertEqual(self.s.day_operation_count(self.uid,'2026-12-07','ARS'),1)
    def test_input_without_prompt(self):
        d=self.api('menu_open',screen='settings')
        with self.assertRaises(ValueError):self.value(d,'1000')
    def test_mode_updates_rules(self):
        self.api('finance_mode',mode='compact');self.assertEqual(self.rules.finance_mode(self.uid),'compact')
if __name__=='__main__':unittest.main()
