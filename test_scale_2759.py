import tempfile,unittest
from unittest.mock import patch,Mock
from contextlib import closing
from datetime import date,timedelta,datetime
from storage import Storage
from finance_parser import Transaction
from test_google_live_2724 import FakeSheets,CID,SID
import bot,google_menu as gm,google_auto as auto,google_weekly as w,google_sheets as gs,ui

A='2026-11-19'; B='2026-11-26'
class SelectedWeek(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory();self.addCleanup(t.cleanup);self.s=Storage(t.name);self.remote=FakeSheets()
        for x in (auto.SESSIONS,auto.ALL_SESSIONS,auto.REQUESTS,auto.ALL_REQUESTS,auto.STATUS):x.clear();self.addCleanup(x.clear)
        for name,value in [('STORE',self.s),('OWNER_ID',CID)]:
            p=patch.object(bot,name,value);p.start();self.addCleanup(p.stop)
        for obj,name in ((bot,'render'),(bot.MEGA,'mark_dirty'),(gm,'_notify')):
            p=patch.object(obj,name);p.start();self.addCleanup(p.stop)
        self.s.add_transaction(CID,'a',A,Transaction(12345678,'ARS','a',False),1)
        self.s.add_transaction(CID,'b',B,Transaction(-9999900,'ARS','b',False),2)
    def sync(self,start):return w.sync_week(self.remote,self.s,CID,SID,start,lambda:None,{})
    def sheet(self,start):
        title=gs.operations_titles(str(CID),*gs.period('thu',start),weekly=True)[0]
        return next(g for g in self.remote.sheets.values() if g['title']==title)
    def section(self,start):
        g=self.sheet(start);d=g['data'];row=next(r for (r,c),v in d.items() if c==0 and v=='section:ARS');return d[row,1]
    def select(self,start):gm.select(bot,CID,'thu',*gs.period('thu',start));self.s.update_panel(CID,view_screen='google_mode2')
    def test_toggle_is_deferred_and_week_local(self):
        self.sync(A);self.sync(B);self.remote.writes.clear();self.select(A)
        gm.handle(bot,CID,CID,gm.SCALE_FULL);gm.handle(bot,CID,CID,gm.SCALE_FULL)
        self.assertTrue(self.s.google_display(CID,A)[0]);self.assertFalse(self.s.google_display(CID,B)[0]);self.assertFalse(auto.REQUESTS);self.assertFalse(self.remote.writes)
        self.assertEqual(self.section(A),'ARS');self.assertEqual(self.section(B),'ARS')
        text,kb=gm.view(bot,CID,'google_mode2');self.assertIn('÷1000',text);self.assertIn(gm.SCALE_THOUSANDS,str(kb))
        old=dict(self.sheet(B)['data']);self.sync(A);self.assertEqual(self.section(A),'ARS · тыс.');self.assertEqual(self.sheet(B)['data'],old)
        self.assertEqual(self.s.transaction_by_key(CID,'a')['amount_minor'],12345678)
        self.remote.writes.clear();self.sync(A);self.assertFalse(self.remote.writes)
        self.select(B);gm.handle(bot,CID,CID,gm.SCALE_FULL);self.sync(B);self.assertEqual(self.section(B),'ARS · тыс.')
        self.select(A);gm.handle(bot,CID,CID,gm.SCALE_THOUSANDS);self.sync(A);self.assertEqual(self.section(A),'ARS');self.assertEqual(self.section(B),'ARS · тыс.')
        self.assertFalse(Storage(self.s.root).google_display(CID,A)[0]);self.assertTrue(Storage(self.s.root).google_display(CID,B)[0])
    def test_ars_only_scale_and_migrate_old_format(self):
        self.s.add_transaction(CID,'usd',A,Transaction(123400,'USD','usd income',False),3)
        self.s.add_transaction(CID,'eur',A,Transaction(-456700,'EUR','eur expense',False),4)
        self.select(A);gm.handle(bot,CID,CID,gm.SCALE_FULL);self.sync(A)
        g=self.sheet(A);data=g['data'];positions={v:r for (r,c),v in data.items() if c==0 and v}
        for cc in ('USD','EUR'):self.assertEqual(data[positions['section:'+cc],1],cc)
        def formats():
            return [q['repeatCell'] for write in self.remote.writes for q in write['requests'] if 'repeatCell' in q and 'numberFormat' in q['repeatCell']['cell']['userEnteredFormat']]
        def scaled_rows():
            return {r for q in formats() if q['cell']['userEnteredFormat']['numberFormat']==w.THOUSANDS for r in range(q['range']['startRowIndex']+1,q['range']['endRowIndex']+1)}
        self.assertEqual(scaled_rows(),set(range(positions['section:ARS'],positions['end:ARS']+1)))
        self.assertTrue(all(q['range']['endRowIndex']<=positions['end:ARS'] for q in formats() if q['cell']['userEnteredFormat']['numberFormat']==w.THOUSANDS))
        # Repair an old v3 tab on its next update, not through a mass refresh.
        data[1,1]='display-v3:1';data[positions['section:USD'],1]='USD · тыс.';data[positions['section:EUR'],1]='EUR · тыс.'
        self.remote.writes.clear();self.sync(A)
        for cc in ('USD','EUR'):
            self.assertEqual(data[positions['section:'+cc],1],cc)
            self.assertTrue(any(q['range']['startRowIndex']==positions['section:'+cc]-1 and q['cell']['userEnteredFormat']['numberFormat']==w.MONEY for q in formats()))
        self.remote.writes.clear();self.sync(A);self.assertFalse(self.remote.writes)
        self.s.update_panel(CID,currency='USD');text,kb=gm.view(bot,CID,'google_mode2');self.assertNotIn(gm.SCALE_THOUSANDS,str(kb));self.assertNotIn(gm.SCALE_FULL,str(kb))
        gm.handle(bot,CID,CID,gm.SCALE_THOUSANDS);self.assertTrue(self.s.google_display(CID,A)[0]);self.assertFalse(auto.REQUESTS)
        gm.handle(bot,CID,CID,gm.nav_labels('thu',*gs.period('thu',A))[2]);self.assertEqual(gm.selection(bot,CID)[1],B)
        self.select(A);self.s.update_panel(CID,currency='ARS');gm.handle(bot,CID,CID,gm.SCALE_THOUSANDS)
        self.remote.writes.clear();self.sync(A)
        self.assertTrue(formats());self.assertTrue(all(q['range']['endRowIndex']<=positions['end:ARS'] for q in formats()))
        self.assertFalse(self.s.google_display(CID,A)[0]);self.assertEqual(data[positions['section:ARS'],1],'ARS')

    def test_manual_selected_only_even_when_auto_dirty(self):
        session=auto.Session(SID);session.control_ready=True;session.week_bootstrapped=True;session.pending_weeks.add(B);auto.SESSIONS[CID]=session
        auto.request_week(CID,A)
        with patch.object(gm,'mode_enabled',return_value=True),patch.object(auto.live,'sync_week',return_value=['https://example.invalid']) as sync:
            auto.sync_chat(bot,CID,SID,'week')
        self.assertEqual([x.args[4] for x in sync.call_args_list],[A]);self.assertIn(B,session.pending_weeks)
    def test_preference_is_journaled_and_non_thu_ignored(self):
        self.select(A);gm.handle(bot,CID,CID,gm.SCALE_FULL)
        with closing(self.s.connect(CID,'ui')) as d:
            row=d.execute("SELECT row_json FROM critical_events WHERE table_name='ui_preferences' AND key_json LIKE '%google-week:%'").fetchone()
            self.assertIsNotNone(row)
        gm.select(bot,CID,'today',A,A);gm.handle(bot,CID,CID,gm.SCALE_THOUSANDS);self.assertTrue(self.s.google_display(CID,A)[0])

class HotPath(unittest.TestCase):
    def test_summary_and_movement_count(self):
        t=tempfile.TemporaryDirectory();self.addCleanup(t.cleanup);s=Storage(t.name)
        for i,(day,amount) in enumerate(((A,100),(B,-50),(B,25))):s.add_transaction(CID,str(i),day,Transaction(amount,'ARS','x',False),i+1)
        connect=s.connect;sql=[]
        def traced(*args,**kw):
            d=connect(*args,**kw);d.set_trace_callback(sql.append);return d
        with patch.object(s,'connect',side_effect=traced):
            self.assertEqual(s.summary(CID,B,'ARS'),dict(opening=100,income=25,expense=50,closing=75,chat_balance=75))
            self.assertEqual(len([q for q in sql if q.lstrip().upper().startswith('SELECT')]),1)
            sql.clear();rows,more=s.day_movements(CID,B,'ARS');self.assertFalse(more);self.assertEqual([r['month_number'] for r in rows],[3,2]);self.assertEqual(len([q for q in sql if q.lstrip().upper().startswith('SELECT')]),2)
            rows,more=s.day_movements(CID,B,'ARS',limit=1);self.assertTrue(more);self.assertEqual(rows[0]['month_number'],3)
        self.assertTrue(s.verify_finance(CID)['ok'])
if __name__=='__main__':unittest.main()
