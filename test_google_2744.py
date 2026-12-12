import tempfile, unittest
from unittest.mock import patch
from storage import Storage
from finance_parser import Transaction
from test_google_live_2724 import FakeSheets,CID,SID
import google_weekly as w,google_sheets as gs,google_menu as gm,google_auto as auto,bot,google_live

DAY='2026-11-26'
class Display(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory();self.addCleanup(t.cleanup);self.store=Storage(t.name);self.remote=FakeSheets()
    def sync(self):return w.sync_week(self.remote,self.store,CID,SID,DAY,lambda:None,{})
    def grid(self):
        g=next(iter(self.remote.sheets.values()));d=g['data'];i={v:r for (r,c),v in d.items() if c==0};return g,d,i
    def formats(self):return [q['repeatCell'] for b in self.remote.writes for q in b['requests'] if 'repeatCell' in q]
    def test_existing_week_scale_people_orange_and_formula(self):
        self.store.add_transaction(CID,'t',DAY,Transaction(12345678,'ARS','cash',False),1)
        self.sync();g,d,i=self.grid();uid=self.store.transaction_by_key(CID,'t')['uid'];row=i['tx:'+uid];self.assertEqual(d[row,3],123456.78)
        d[1,1]='old';d[i['people:ARS'],3]=7;d[i['reserve:ARS'],3]=1200;d[i['foodper:ARS'],3]='=IFERROR(1,0)'
        self.store.set_google_display(CID,'google_thousands',1);self.store.set_google_display(CID,'google_people',4)
        self.remote.writes.clear();self.sync();g,d,i=self.grid()
        self.assertEqual(d[i['tx:'+uid],3],123456.78);self.assertEqual(d[i['people:ARS'],3],4);self.assertEqual(d[i['reserve:ARS'],3],1200)
        self.assertEqual(d[i['foodper:ARS'],3],f'=IFERROR(D{i["food:ARS"]}/(7*D{i["people:ARS"]}*D{i["rate:ARS"]}))')
        formats=self.formats();self.assertTrue(any(q['cell']['userEnteredFormat'].get('numberFormat')==w.THOUSANDS for q in formats));self.assertTrue(any(q['cell']['userEnteredFormat'].get('backgroundColor')==w.ORANGE and q['range']['startRowIndex']==i['gap:ARS:'+DAY]-1 for q in formats))
        self.assertTrue(any(q['cell']['userEnteredFormat'].get('numberFormat')==w.MONEY and q['range']['startRowIndex']==i['foodper:ARS']-1 for q in formats))
        self.assertEqual(d[i['section:ARS'],1],'ARS · тыс.');self.remote.writes.clear();self.sync();self.assertFalse(self.remote.writes)
        self.store.set_google_display(CID,'google_thousands',0);self.store.set_google_display(CID,'google_people',0);self.sync();g,d,i=self.grid();self.assertEqual(d[i['people:ARS'],3],4);self.assertEqual(d[i['section:ARS'],1],'ARS')
    def test_other_period_unscaled_and_default_people(self):
        self.store.set_google_display(CID,'google_thousands',1)
        w.sync_period(self.remote,self.store,CID,SID,DAY,DAY,lambda:None)
        _,d,i=self.grid();self.assertEqual(d[i['section:ARS'],1],'ARS');self.assertEqual(d[i['people:ARS'],3],1)
    def test_settings_input(self):
        with patch.object(bot,'STORE',self.store),patch.object(bot,'render'),patch.object(bot.MEGA,'mark_dirty'):
            gm.select(bot,CID,'thu',*gs.period('thu',DAY));bot.set_screen(CID,'google_mode2');gm.handle(bot,CID,CID,gm.SCALE_FULL);gm.handle(bot,CID,CID,gm.DISPLAY2);gm.handle(bot,CID,CID,gm.PEOPLE2)
            self.assertTrue(gm.consume(bot,CID,CID,'0'));self.assertEqual(self.store.google_display(CID,DAY),(True,0))
            self.assertTrue(gm.consume(bot,CID,CID,'5'));self.assertEqual(self.store.google_display(CID,DAY),(True,5));self.assertEqual(self.store.google_display(CID+1),(False,0))
            gm.handle(bot,CID,CID,gm.PEOPLE_MANUAL);self.assertEqual(self.store.google_display(CID,DAY),(True,0))
    def test_mode1_integer_without_changing_amount(self):
        self.store.add_transaction(CID,'t',DAY,Transaction(123456,'ARS','cash',False),1)
        a=google_live.AllSheet(self.remote,SID,CID);a.reconcile(self.store,CID,lambda:None)
        self.assertTrue(any(q['cell']['userEnteredFormat'].get('numberFormat',{}).get('pattern')=='#,##0;-#,##0' for q in self.formats()))
        g=next(iter(self.remote.sheets.values()));self.assertEqual(g['data'][3,2],1234.56)
        self.remote.writes.clear();a=google_live.AllSheet(self.remote,SID,CID);a.reconcile(self.store,CID,lambda:None);self.assertFalse(self.remote.writes)

if __name__=='__main__':unittest.main()
