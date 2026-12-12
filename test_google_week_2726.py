import tempfile, unittest, re
from contextlib import closing
from unittest.mock import patch
from datetime import date
import google_live as live, google_weekly as weekly, google_sheets as gs, google_auto as auto
from storage import Storage
from finance_parser import Transaction
from test_google_live_2724 import FakeSheets,CID,SID
import bot,google_menu as gm
START='2026-11-19'

class Weekly(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory();self.addCleanup(t.cleanup);self.s=Storage(t.name);self.r=FakeSheets()
    def add(self,key,amount,cc='ARS',day='2026-11-20',note='hello'):
        self.s.add_transaction(CID,key,day,Transaction(amount,cc,note,False),1)
        return self.s.transaction_by_key(CID,key)['uid']
    def sync(self,start=START):
        return live.sync_week(self.r,self.s,CID,SID,start,lambda:None,{})
    def grid(self,start=START):
        g=next(g for g in self.r.sheets.values() if g['title'].startswith(gs.period_title(start,(date.fromisoformat(start)+__import__('datetime').timedelta(days=6)).isoformat(),'thu')+' · ') and g['title'].endswith(weekly.SUFFIX));data=g['data'];idx={v:r for (r,c),v in data.items() if c==0 and v};return g,data,idx
    def test_layout_formula_and_zero(self):
        self.add('before',100000,day='2026-11-18');a=self.add('a',-12300,note='=NOT A FORMULA');b=self.add('b',0,day='2026-11-22');u=self.add('usd',9000,'USD')
        self.assertEqual(len(self.sync()),1);g,d,i=self.grid();self.assertLess(i['section:ARS'],i['section:USD']);self.assertEqual(d[i['opening:ARS'],3],1000)
        self.assertEqual(d[i['tx:'+a],2],'=NOT A FORMULA');self.assertEqual(d[i['tx:'+a],4],123);self.assertEqual(g['notes'][i['tx:'+a],4],'=NOT A FORMULA')
        self.assertEqual(d[i['tx:'+b],3],0);self.assertEqual(d[i['tx:'+u],3],90);self.assertIn('gap:ARS:2026-11-22',i)
        self.assertEqual(d[i['total:ARS'],3],f'=SUM(D{i["opening:ARS"]+1}:D{i["total:ARS"]-1})')
        self.assertEqual(d[i['cash:ARS'],3],f'=D{i["opening:ARS"]}+D{i["income:ARS"]}-D{i["expense:ARS"]}')
        self.assertTrue(any(v.get('userEnteredValue',{}).get('stringValue')=='=NOT A FORMULA' for batch in self.r.writes for q in batch['requests'] for row in q.get('updateCells',{}).get('rows',[]) for v in row['values']))
        self.r.writes.clear();self.sync();self.assertFalse(self.r.writes)
    def test_working_formula_migrates_old_sheets(self):
        self.add('a',10000);self.sync();g,d,i=self.grid()
        for cc in ('ARS','USD'):
            row=i['working:'+cc];cash=i['cash:'+cc];reserve=i['reserve:'+cc]
            self.assertEqual(d[row,3],f'=D{cash}-D{reserve}')
            d[row,3]=f'=D{cash}-MIN(MAX(D{cash},0),MAX(D{reserve},0))'
            d[reserve,3]=200
        self.r.writes.clear();self.sync();g,d,i=self.grid()
        for cc in ('ARS','USD'):
            self.assertEqual(d[i['working:'+cc],3],f'=D{i["cash:"+cc]}-D{i["reserve:"+cc]}')
            self.assertEqual(d[i['reserve:'+cc],3],200)
        self.assertTrue(self.r.writes);self.r.writes.clear();self.sync();self.assertFalse(self.r.writes)
    def test_insert_delete_keeps_manual_and_other_rows(self):
        a=self.add('a',-100,day='2026-11-22');u=self.add('usd',200,'USD');self.sync();g,d,i=self.grid()
        d[i['reserve:ARS'],3]=450;d[i['people:ARS'],3]=5;d[i['rate:ARS'],3]=1560;d[i['reserve:USD'],3]=10
        self.r.writes.clear();b=self.add('new',300,day='2026-11-20');self.sync();g,d,i=self.grid()
        self.assertLess(i['tx:'+b],i['tx:'+a]);self.assertEqual(d[i['reserve:ARS'],3],450);self.assertEqual(d[i['people:ARS'],3],5);self.assertEqual(d[i['rate:ARS'],3],1560);self.assertEqual(d[i['reserve:USD'],3],10)
        self.assertEqual(d[i['tx:'+u],3],2);self.assertTrue(any('insertDimension' in q for q in self.r.writes[-1]['requests']))
        untouched={i['tx:'+a]-1,i['tx:'+u]-1};self.assertFalse(any(q.get('updateCells',{}).get('start',{}).get('rowIndex') in untouched for q in self.r.writes[-1]['requests']))
        self.s.delete_transaction_by_uid(CID,b);self.sync();g,d,i=self.grid();self.assertNotIn('tx:'+b,i);self.assertEqual(d[i['reserve:USD'],3],10);self.assertEqual(d[i['people:ARS'],3],5)
        self.assertTrue(any('deleteDimension' in q for q in self.r.writes[-1]['requests']))
    def test_category_move_and_description_notes(self):
        a=self.add('a',-100);self.sync();self.s.add_category(CID,'ПРОДУКТЫ','ARS')
        with closing(self.s.connect(CID)) as db:db.execute("UPDATE ledger SET category_id=(SELECT id FROM categories WHERE name='ПРОДУКТЫ'),category_manual=1 WHERE uid=?",(a,))
        self.sync();g,d,i=self.grid();header=i['header:ARS'];cat=next(c for (r,c),v in d.items() if r==header and v=='ПРОДУКТЫ');old=next(c for (r,c),v in d.items() if r==header and v=='Без статьи');self.assertEqual(d[i['tx:'+a],cat],1);self.assertEqual(d[i['tx:'+a],old],'');self.assertEqual(d[i['food:ARS'],3],f'={live.col(cat)}{i["total:ARS"]}')
        self.s.edit_transaction_by_uid(CID,a,Transaction(-100,'ARS','changed',False));self.sync();g,d,i=self.grid();self.assertEqual(g['notes'][i['tx:'+a],cat],'changed')
    def test_move_currency_date_and_week(self):
        a=self.add('a',-100);self.sync();g,d,i=self.grid();d[i['reserve:USD'],3]=50
        self.s.edit_transaction_by_uid(CID,a,Transaction(300,'USD','move',False),'2026-11-23');self.sync();g,d,i=self.grid();self.assertGreater(i['tx:'+a],i['section:USD']);self.assertEqual(d[i['tx:'+a],3],3);self.assertEqual(d[i['reserve:USD'],3],50)
        self.s.edit_transaction_by_uid(CID,a,Transaction(300,'USD','move',False),'2026-11-26');self.sync();self.sync('2026-11-26');self.assertNotIn('tx:'+a,self.grid()[2]);self.assertIn('tx:'+a,self.grid('2026-11-26')[2])
    def test_unknown_result_no_duplicate(self):
        self.sync();a=self.add('a',100);self.r.fail_after=True
        with self.assertRaises(gs.GoogleError):self.sync()
        self.sync();g,d,i=self.grid();self.assertEqual(sum(v=='tx:'+a for (r,c),v in d.items() if c==0),1)
    def test_legacy_and_foreign_preserved(self):
        legacy=live.ManagedSheet(self.r,SID,str(CID),f'Переправа · {CID} · {START} · ARS','week:'+START+':ARS',['Дата','Приход','Расход','Движение']);self.sync();self.assertEqual(len(self.r.sheets),2)
        g,d,i=self.grid();d[1,0]='foreign';self.r.writes.clear()
        with self.assertRaises(gs.GoogleError):self.sync()
        self.assertFalse(self.r.writes)
    def test_opening_recomputed_from_earlier_edits(self):
        a=self.add('a',1000,day='2026-11-18');self.sync();self.assertEqual(self.grid()[1][self.grid()[2]['opening:ARS'],3],10)
        self.s.edit_transaction_by_uid(CID,a,Transaction(2500,'ARS','changed',False));self.sync();g,d,i=self.grid();self.assertEqual(d[i['opening:ARS'],3],25)
    def test_scheduler_updates_current_only_and_manual_past(self):
        from datetime import datetime,timedelta
        current=gs.period('thu',datetime.now(bot.TZ).date().isoformat())[0]
        past=(date.fromisoformat(current)-timedelta(days=7)).isoformat()
        older=(date.fromisoformat(past)-timedelta(days=7)).isoformat()
        auto.SESSIONS.clear();auto.STATUS.clear();auto.REQUESTS.clear();auto.ALL_REQUESTS.clear()
        self.addCleanup(auto.SESSIONS.clear)
        with patch.object(bot,'STORE',self.s),patch.object(bot,'OWNER_ID',CID),patch.object(gm,'target',return_value=SID),patch.object(gs,'Client',return_value=self.r),patch.object(gm,'_notify'):
            uid=self.add('old',1000,day=older)
            auto.REQUESTS[CID]=past;auto.sync_chat(bot,CID,SID)
            auto.sync_chat(bot,CID,SID)
            _,d,i=self.grid(past);self.assertEqual(d[i['opening:ARS'],3],10)
            self.s.edit_transaction_by_uid(CID,uid,Transaction(2500,'ARS','changed',False))
            auto.sync_chat(bot,CID,SID)
            _,d,i=self.grid(past);self.assertEqual(d[i['opening:ARS'],3],10)
            _,d,i=self.grid(current);self.assertEqual(d[i['opening:ARS'],3],25)
            auto.REQUESTS[CID]=past;auto.sync_chat(bot,CID,SID)
            _,d,i=self.grid(past);self.assertEqual(d[i['opening:ARS'],3],25)
    def test_growth_many_rows(self):
        self.sync()
        for k in range(120):self.add(str(k),100)
        self.sync();g,d,i=self.grid();self.assertEqual(sum(k.startswith('tx:') for k in i),120);self.assertGreater(i['section:USD'],120)
        self.r.writes.clear();self.sync();self.assertFalse(self.r.writes)

if __name__=='__main__':unittest.main()
