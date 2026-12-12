import tempfile,unittest
from contextlib import closing
from unittest.mock import patch,Mock
import bot,google_menu as gm,google_auto as auto,google_technical as tech,google_sheets as gs,google_weekly as weekly
from storage import Storage
from finance_parser import Transaction
from test_google_live_2724 import FakeSheets,CID,SID
from test_bot_271 import FakeTG

class Modes(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory();self.addCleanup(t.cleanup);self.s=Storage(t.name);self.r=FakeSheets()
        for name,value in [('STORE',self.s),('OWNER_ID',CID),('TG',FakeTG())]:
            p=patch.object(bot,name,value);p.start();self.addCleanup(p.stop)
        for obj,name,val in [(gm,'target',SID),(gs,'service_email','test@example.com')]:
            p=patch.object(obj,name,return_value=val);p.start();self.addCleanup(p.stop)
        p=patch.object(bot.MEGA,'mark_dirty');p.start();self.addCleanup(p.stop)
        for d in (auto.SESSIONS,auto.ALL_SESSIONS,auto.REQUESTS,auto.ALL_REQUESTS,auto.STATUS):d.clear();self.addCleanup(d.clear)
        auto.RUNNING.clear();self.addCleanup(auto.RUNNING.clear)
        self.s.update_panel(CID,view_date='2026-11-26',view_screen='day',currency='ARS')
        p=patch.object(bot,'today',return_value='2026-11-26');p.start();self.addCleanup(p.stop)
    def press(self,txt):self.assertTrue(gm.handle(bot,CID,CID,txt))
    def toggle(self,n,on):
        self.press(gm.MODES_HOME);self.press(next(k for k,v in gm.TOGGLES.items() if v==(n,on)))
    def test_defaults_and_durable_switches(self):
        self.assertEqual([gm.mode_enabled(bot,CID,n) for n in (1,2,3)],[True,True,False])
        for n in (1,2,3):self.toggle(n,n==3)
        self.assertEqual([gm.mode_enabled(bot,CID,n) for n in (1,2,3)],[False,False,True]);self.assertTrue(tech.enabled(bot,CID))
        with bot.tenant_rules(CID).connection(CID) as db:
            self.assertEqual(db.execute("SELECT value FROM settings WHERE key='google_mode_1_enabled'").fetchone()[0],'0')
        gm.handle(bot,-100,CID,gm.MODES_HOME);self.assertFalse(gm.mode_enabled(bot,CID,1))
    def test_disabled_financial_modes_no_network(self):
        self.toggle(1,False);self.toggle(2,False)
        with patch.object(gs,'Client') as client:
            auto.sync_chat(bot,CID,SID);client.assert_not_called()
            self.press(gm.MODE1);self.press(gm.ALL);self.press(gm.MODE2);self.press(gm.APPLY)
            client.assert_not_called();self.assertFalse(auto.REQUESTS);self.assertFalse(auto.ALL_REQUESTS)
    def test_mode2_only(self):
        self.toggle(1,False)
        with patch.object(gs,'Client',return_value=self.r),patch.object(gm,'_notify'):
            auto.sync_chat(bot,CID,SID)
        self.assertTrue(self.r.sheets);self.assertTrue(all(g['title'].endswith(weekly.SUFFIX) for g in self.r.sheets.values()))
    def test_mode1_only_and_catchup(self):
        self.toggle(2,False)
        with patch.object(gs,'Client',return_value=self.r),patch.object(gm,'_notify'):
            auto.sync_chat(bot,CID,SID)
            self.assertTrue(all('Вся база' in g['title'] for g in self.r.sheets.values()))
            self.s.add_transaction(CID,'new','2026-11-25',Transaction(100,'ARS','test',False),1)
            self.toggle(2,True);auto.sync_chat(bot,CID,SID)
            self.assertTrue(any(g['title'].endswith(weekly.SUFFIX) for g in self.r.sheets.values()))
    def test_period_selection_and_custom(self):
        self.press(gm.HOME);self.press(gm.MODE2)
        self.assertEqual(gm.selection(bot,CID),('thu','2026-11-26','2026-12-02'))
        self.press('📅 Google · Прошлый месяц');self.assertEqual(gm.selection(bot,CID)[1:],('2026-10-01','2026-10-31'))
        self.press(gm.NEXT);self.assertEqual(gm.selection(bot,CID)[1:],('2026-11-01','2026-11-30'))
        self.press(gm.CUSTOM);self.assertTrue(gm.consume(bot,CID,CID,'05.11.2026 02.11.2026'))
        self.assertEqual(self.s.state(CID,CID)['action'],'google_period_input')
        self.assertTrue(gm.consume(bot,CID,CID,'01.11.2026 05.11.2026'));self.assertEqual(gm.selection(bot,CID),('custom','2026-11-01','2026-11-05'))
        self.assertFalse(gm.consume(bot,CID,CID,'100 продукты'))
        self.press(gm.PREV);self.assertEqual(gm.selection(bot,CID)[1:],('2026-10-27','2026-10-31'))
    def test_manual_period_dispatch(self):
        self.press(gm.MODE2);self.press('📅 Google · Сегодня')
        self.s.add_transaction(CID,'new','2026-11-26',Transaction(100,'ARS','test',False),1)
        with patch.object(gs,'Client',return_value=self.r),patch.object(gm,'_run',side_effect=lambda b,c,j,s,**kw:j()):self.press(gm.APPLY)
        g=next(iter(self.r.sheets.values()));self.assertTrue(g['title'].startswith('26.11.26 (день) · ') and g['title'].endswith(weekly.SUFFIX));self.assertIn('test',g['data'].values())
        self.assertTrue(any(isinstance(v,str) and '1*D' in v for v in g['data'].values()))
    def test_all_period_stable_tab(self):
        self.s.add_transaction(CID,'a','2026-11-25',Transaction(100,'ARS','a',False),1)
        weekly.sync_period(self.r,self.s,CID,SID,'2026-11-25','2026-11-25',lambda:None,all_data=True)
        self.s.add_transaction(CID,'b','2026-11-26',Transaction(200,'USD','b',False),1)
        weekly.sync_period(self.r,self.s,CID,SID,'2026-11-25','2026-11-26',lambda:None,all_data=True)
        self.assertEqual(len(self.r.sheets),1);self.assertIn('b',next(iter(self.r.sheets.values()))['data'].values())
    def test_separate_worker_admission(self):
        with patch.object(auto.threading,'Thread') as thread:
            auto.run_once(bot);self.assertEqual(thread.call_count,2)
            self.assertIn((CID,'all'),auto.RUNNING);self.assertIn((CID,'week'),auto.RUNNING)
            auto.run_once(bot);self.assertEqual(thread.call_count,2)
    def test_guard_after_disable(self):
        self.toggle(2,False)
        with self.assertRaisesRegex(gs.GoogleError,'выключен'):gm.mode_guard(bot,CID,SID,2)
        gm.mode_guard(bot,CID,SID,1)

if __name__=='__main__':unittest.main()
