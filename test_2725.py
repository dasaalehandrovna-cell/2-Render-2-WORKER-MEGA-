import json
import tempfile
import unittest
from contextlib import closing
from unittest.mock import patch
import bot, ui, google_technical as tech, google_menu as gm, google_sheets as gs
from storage import Storage
from finance_parser import Transaction
from forwarding_sql import ForwardStore
from test_google_live_2724 import FakeSheets, SID
from test_bot_271 import FakeTG
CID=123456; DAY='2026-11-25'

class TechnicalTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup);self.s=Storage(temp.name);self.remote=FakeSheets()
        self.connect=lambda:self.s.connect(CID)
        self.m=tech.Module(self.connect,self.remote,SID,'test_scope','finance')
        tech.SESSIONS.clear();tech.DISABLED.clear();tech.STATUS.clear()
    def add(self,key,amount=-100,day=DAY):
        self.s.add_transaction(CID,key,day,Transaction(amount,'ARS','fuel',False),1)
        return self.s.transaction_by_key(CID,key)
    def guard(self):pass
    def baseline(self,m=None):
        m=m or self.m
        for _ in range(100):
            if m.initial:return
            m.reconcile(self.guard)
        self.fail('baseline did not finish')
    def pending(self):
        with closing(self.connect()) as db:return db.execute('SELECT COUNT(*) FROM google_tech_pending').fetchone()[0]
    def test_disabled_no_remote_and_no_capture(self):
        self.add('a');self.assertEqual(self.pending(),0)
        with patch.object(bot,'STORE',self.s),patch.object(bot,'OWNER_ID',CID),patch.object(gs,'Client',return_value=self.remote),patch.object(gm,'target',return_value=SID):
            tech.run_once(bot);self.assertFalse(self.remote.calls);self.assertFalse(tech.enabled(bot,CID))
    def test_baseline_incremental_edit_delete_and_independent_prune(self):
        a=self.add('a');self.baseline();self.assertEqual(self.pending(),0)
        tab,cols,pks=self.m.table('ledger');key=tech.key_of(a,pks);pos=tab.index[key][0]
        self.remote.writes.clear();self.assertEqual(self.m.drain(self.guard),0);self.assertFalse(self.remote.writes)
        self.s.edit_transaction_by_uid(CID,a['uid'],Transaction(-999,'ARS','changed',False));self.assertGreater(self.pending(),0)
        with closing(self.connect()) as db:db.execute('DELETE FROM critical_events')
        self.assertGreater(self.pending(),0);self.m.drain(self.guard);self.assertEqual(self.pending(),0)
        self.assertEqual(tab.index[key][0],pos)
        grid=self.remote.sheets[tab.sheet.gid]['data'];self.assertEqual(grid[pos,cols.index('amount_minor')+2],'-999')
        self.s.delete_transaction_by_uid(CID,a['uid']);self.m.drain(self.guard);self.assertEqual(grid[pos,1],'Удалено')
    def test_ambiguous_write_reconcile_without_duplicate(self):
        self.baseline();a=self.add('b');self.remote.fail_after=True
        with self.assertRaises(gs.GoogleError):self.m.drain(self.guard)
        self.assertGreater(self.pending(),0)
        self.m.tables.clear();self.m.journal=None;self.m.drain(self.guard)
        tab,cols,pks=self.m.table('ledger');self.assertEqual(len(tab.index),1);self.assertIn(tech.key_of(a,pks),tab.index);self.assertEqual(self.pending(),0)
    def test_disabled_guard_stops_write(self):
        self.baseline();self.add('c');self.remote.writes.clear()
        def stop():raise gs.GoogleError('disabled')
        with self.assertRaises(gs.GoogleError):self.m.drain(stop)
        self.assertFalse(self.remote.writes);self.assertGreater(self.pending(),0)
    def test_forwarding_technical_queue(self):
        f=ForwardStore(self.s.root,CID);m=tech.Module(lambda:f.connect(CID),self.remote,SID,'test_scope','forwarding')
        self.baseline(m);f.set_setting(CID,'finance_mode','silent');m.drain(self.guard)
        tab,cols,pks=m.table('settings');self.assertIn(tech.canonical({'key':'finance_mode'}),tab.index)
    def test_baseline_more_than_batch(self):
        for i in range(85):self.add(str(i))
        self.baseline();tab,cols,pks=self.m.table('ledger');self.assertEqual(len(tab.index),85)

class ArticleTests(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory();self.addCleanup(t.cleanup);self.s=Storage(t.name)
        self.s.update_panel(CID,view_date=DAY,currency='ARS',view_screen='articles_report',report_start='2026-11-01',report_end=DAY)
    def test_duplicate_category_message(self):
        cat=self.s.add_category(CID,'Бензин')
        with self.assertRaisesRegex(ValueError,'Статья «Бензин» уже существует'):self.s.add_category(CID,'Бензин')
        with self.assertRaisesRegex(ValueError,'уже существует'):self.s.save_category_details(CID,'ARS','Бензин','газ')
        other=self.s.add_category(CID,'Авто')
        with self.assertRaisesRegex(ValueError,'уже существует'):self.s.update_category(CID,other,'Бензин','ARS')
        self.assertNotEqual(cat,other)
    def test_ranges_inclusive_and_no_income(self):
        for i,a in enumerate([-999,-1000,-1500,-2000,-2001,2000]):self.s.add_transaction(CID,str(i),DAY,Transaction(a,'ARS','x',False),1)
        r=self.s.article_report(CID,'2026-11-01',DAY,'ARS',min_minor=1000,max_minor=2000)
        self.assertEqual(r['total'],4500);self.assertEqual(len(r['entries']),3)
    def test_actual_menu_and_input(self):
        with patch.object(bot,'STORE',self.s),patch.object(bot,'TG',FakeTG()),patch.object(bot,'chat_rules',return_value=None),patch.object(bot,'chat_owner',return_value=CID),patch.object(bot,'restore_menu_action',return_value=False):
            def press(txt):self.assertTrue(bot.handle_menu(CID,CID,txt,chat_type='private'))
            press('📅 Свой период');self.assertEqual(self.s.panel(CID)['view_screen'],'report_filter')
            press('📅 Ввести обе даты');self.assertTrue(bot.consume_finance_state(CID,CID,'2026-11-01 2026-11-25'))
            press('💰 От суммы');self.assertTrue(bot.consume_finance_state(CID,CID,'10,50'))
            press('💰 До суммы');self.assertTrue(bot.consume_finance_state(CID,CID,'20'))
            press('✅ Показать расходы');p=self.s.panel(CID);self.assertEqual((p['report_min'],p['report_max']),(1050,2000));self.assertEqual(p['view_screen'],'articles_report')
            press('🧹 Очистить фильтр');self.assertIsNone(self.s.panel(CID)['report_min'])
    def test_report_title(self):
        self.s.add_transaction(CID,'a',DAY,Transaction(-100,'ARS','x',False),1)
        rows=gs.report_rows(self.s,CID,DAY,DAY);self.assertIn('Остаток',rows[0][1]);self.assertNotIn('Конец',rows[0][1])

if __name__=='__main__':unittest.main()
