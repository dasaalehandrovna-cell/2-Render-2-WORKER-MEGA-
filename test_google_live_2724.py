import re
import tempfile
import unittest
import urllib.parse
from contextlib import closing
from datetime import datetime
from unittest.mock import patch, MagicMock
from zoneinfo import ZoneInfo
import bot
import google_live as live
import google_auto as auto
import google_menu as gm
import google_sheets as gs
from storage import Storage
from finance_parser import Transaction
from test_bot_271 import FakeTG

CID=123456; SID='sheet_'+'x'*30; DAY='2026-11-25'

class FakeSheets:
    """Grid emulator implementing the Sheets requests used by both projections."""
    def __init__(self):self.sheets={};self.calls=[];self.writes=[];self.fail_after=False;self.on_write=None
    def _range(self,path):
        title,rg=path.rsplit('!',1);title=title.strip("'");g=next(s for s in self.sheets.values() if s['title']==title)
        a,b=(rg.split(':')+[rg])[:2]
        def pos(x):
            m=re.fullmatch(r'([A-Z]+)(\d+)',x);n=0
            for c in m[1]:n=n*26+ord(c)-64
            return int(m[2]),n-1
        r0,c0=pos(a);r1,c1=pos(b);rows=[]
        for r in range(r0,r1+1):
            row=[g['data'].get((r,c),'') for c in range(c0,c1+1)]
            while row and row[-1]=='':row.pop()
            rows.append(row)
        while rows and not rows[-1]:rows.pop()
        return rows
    def call(self,sid,suffix='',body=None):
        self.calls.append((suffix,body))
        if suffix.startswith('?fields='):
            return {'sheets':[{'properties':{k:v for k,v in g.items() if k not in ('data','notes')}} for g in self.sheets.values()]}
        if suffix.startswith('/values:batchGet?'):
            q=urllib.parse.parse_qs(suffix.split('?',1)[1]);return {'valueRanges':[{'values':self._range(x)} for x in q['ranges']]}
        if suffix.startswith('/values/'):
            return {'values':self._range(urllib.parse.unquote(suffix.split('?',1)[0][8:]))}
        if suffix==':batchUpdate':
            self.writes.append(body)
            for req in body['requests']:
                if 'addSheet' in req:
                    g=dict(req['addSheet']['properties']);g['data']={};g['notes']={};self.sheets[g['sheetId']]=g
                elif 'updateSheetProperties' in req:
                    a=req['updateSheetProperties']['properties'];self.sheets[a['sheetId']]['title']=a['title']
                elif 'appendDimension' in req:
                    a=req['appendDimension'];g=self.sheets[a['sheetId']];g['gridProperties']['rowCount' if a['dimension']=='ROWS' else 'columnCount']+=a['length']
                elif 'insertDimension' in req or 'deleteDimension' in req:
                    insert='insertDimension' in req;a=req['insertDimension' if insert else 'deleteDimension']['range'];g=self.sheets[a['sheetId']]
                    lo,hi=a['startIndex']+1,a['endIndex']+1;n=hi-lo
                    assert hi-1<=g['gridProperties']['rowCount']
                    for key in ('data','notes'):
                        result={}
                        for (r,c),v in g[key].items():
                            if insert:result[r+n if r>=lo else r,c]=v
                            elif not lo<=r<hi:result[r-n if r>=hi else r,c]=v
                        g[key]=result
                    g['gridProperties']['rowCount']+=n if insert else -n
                elif 'updateCells' in req:
                    a=req['updateCells'];start=a['start'];g=self.sheets[start['sheetId']]
                    for ri,row in enumerate(a['rows'],start['rowIndex']+1):
                        for ci,cell in enumerate(row['values'],start['columnIndex']):
                            self.assert_bounds(g,ri,ci)
                            g['data'][ri,ci]=next(iter(cell.get('userEnteredValue',{}).values()),'')
                            if 'note' in a.get('fields',''):g['notes'][ri,ci]=cell.get('note','')
            if self.on_write:
                callback=self.on_write;self.on_write=None;callback()
            if self.fail_after:self.fail_after=False;raise gs.GoogleError('network result unknown')
            return {'replies':[{} for _ in body['requests']]}
        raise AssertionError(suffix)
    def assert_bounds(self,g,r,c):
        assert r<=g['gridProperties']['rowCount'] and c<g['gridProperties']['columnCount']

class LiveTests(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory();self.addCleanup(t.cleanup);self.store=Storage(t.name);self.remote=FakeSheets()
        with closing(self.store.connect(CID)) as db:db.execute('INSERT INTO google_live_control VALUES(1,1)')
    def add(self,key='a',amount=-100,day=DAY,currency='ARS',note='fuel'):
        self.store.add_transaction(CID,key,day,Transaction(amount,currency,note,False),1)
        with closing(self.store.connect(CID)) as db:return db.execute('SELECT uid FROM ledger WHERE event_key=?',(key,)).fetchone()[0]
    def all(self):return live.AllSheet(self.remote,SID,CID)
    def guard(self):pass
    def sync(self,a):
        if a.initial:a.reconcile(self.store,CID,self.guard)
        a.drain(self.store,CID,self.guard)
    def pending(self):
        with closing(self.store.connect(CID)) as db:return db.execute('SELECT COUNT(*) FROM google_live_dirty').fetchone()[0]
    def test_incremental_append_edit_delete_and_idle(self):
        uid=self.add();a=self.all();self.sync(a);r=a.index[uid][0];self.assertEqual(r,3);self.remote.writes.clear()
        self.sync(a);self.assertFalse(self.remote.writes)
        other=self.add('b',200);self.sync(a);self.assertEqual(a.index[other][0],4)
        self.assertEqual(len(self.remote.writes),1);self.assertEqual(self.remote.writes[0]['requests'][-1]['updateCells']['start']['rowIndex'],3)
        self.store.edit_transaction_by_uid(CID,uid,Transaction(-350,'ARS','new',False));self.sync(a)
        self.assertEqual(a.index[uid][0],r);g=self.remote.sheets[a.sheet.gid];self.assertEqual(g['data'][r,2],-3.5);self.assertEqual(g['notes'][r,2],'new')
        self.store.delete_transaction_by_uid(CID,uid);self.sync(a);self.assertEqual(g['data'][r,7],'Удалено');self.assertEqual(g['data'][r,2],'');self.assertEqual(self.pending(),0)
    def test_unknown_result_restart_no_duplicate(self):
        a=self.all();self.sync(a);uid=self.add();self.remote.fail_after=True
        with self.assertRaises(gs.GoogleError):a.drain(self.store,CID,self.guard)
        self.assertEqual(self.pending(),1);a=self.all();self.sync(a);self.assertEqual(a.index[uid][0],3);self.assertEqual(len(a.index),1);self.assertEqual(self.pending(),0)
    def test_concurrent_edit_is_not_acked(self):
        a=self.all();self.sync(a);uid=self.add();self.remote.on_write=lambda:self.store.edit_transaction_by_uid(CID,uid,Transaction(-200,'ARS','during IO',False))
        a.drain(self.store,CID,self.guard);self.assertEqual(self.pending(),1);self.sync(a);self.assertEqual(self.remote.sheets[a.sheet.gid]['data'][3,2],-2);self.assertEqual(self.pending(),0)
    def test_foreign_tab_never_overwritten(self):
        a=self.all();g=self.remote.sheets[a.sheet.gid];g['data'][1,0]='foreign';self.remote.writes.clear()
        with self.assertRaises(gs.GoogleError):self.all()
        self.assertFalse(self.remote.writes)
    def test_uid_moved_never_overwrites_other_row(self):
        uid=self.add();a=self.all();self.sync(a);g=self.remote.sheets[a.sheet.gid];g['data'][3,5]='different'
        self.store.edit_transaction_by_uid(CID,uid,Transaction(99,'USD','changed',False));self.remote.writes.clear()
        with self.assertRaises(gs.GoogleError):a.drain(self.store,CID,self.guard)
        self.assertFalse(self.remote.writes);self.assertEqual(self.pending(),1)
    def test_category_rename_and_date_move(self):
        uid=self.add();cat=self.store.add_category(CID,'old','ARS')
        with closing(self.store.connect(CID)) as db:
            catid=db.execute("SELECT id FROM categories WHERE name='old'").fetchone()[0]
            db.execute('UPDATE ledger SET category_id=? WHERE uid=?',(catid,uid))
        a=self.all();self.sync(a)
        with closing(self.store.connect(CID)) as db:db.execute('UPDATE categories SET name=? WHERE id=?',('new',catid))
        self.sync(a);self.assertEqual(self.remote.sheets[a.sheet.gid]['data'][3,4],'new')
        self.store.edit_transaction_by_uid(CID,uid,Transaction(-200,'ARS','moved',False),'2026-11-26')
        with closing(self.store.connect(CID)) as db:self.assertEqual({r[0] for r in db.execute('SELECT day_key FROM google_week_dirty')},{DAY,'2026-11-26'})
    def test_week_single_currency_blocks_and_cell_delta(self):
        uid=self.add();self.add('b',500,currency='USD');cache={};start='2026-11-19'
        urls=live.sync_week(self.remote,self.store,CID,SID,start,self.guard,cache);self.assertEqual(len(urls),1)
        g=next(iter(self.remote.sheets.values()));grid=g['data'];idx={v:r for (r,c),v in grid.items() if c==0}
        self.assertLess(idx['section:ARS'],idx['section:USD']);self.assertEqual(grid[idx['tx:'+uid],4],1)
        self.remote.writes.clear();live.sync_week(self.remote,self.store,CID,SID,start,self.guard,cache);self.assertFalse(self.remote.writes)
        self.store.edit_transaction_by_uid(CID,uid,Transaction(-200,'ARS','more fuel',False));live.sync_week(self.remote,self.store,CID,SID,start,self.guard,cache)
        self.assertEqual(len(self.remote.writes),1);self.assertEqual(grid[idx['tx:'+uid],4],2)
        self.assertTrue(all(r['updateCells']['start']['rowIndex']==idx['tx:'+uid]-1 for r in self.remote.writes[0]['requests']))
    def test_disabled_control_no_dirty_keys(self):
        with closing(self.store.connect(CID)) as db:db.execute('UPDATE google_live_control SET enabled=0')
        self.add();self.assertEqual(self.pending(),0)
    def test_schedules(self):
        now=datetime(2026,11,25,5,1,tzinfo=ZoneInfo('America/Argentina/Buenos_Aires'))
        self.assertFalse(auto.due('manual',{},now,True,DAY));self.assertTrue(auto.due('change',{},now,False,DAY));self.assertFalse(auto.due('change',{'week':DAY},now,False,DAY))
        for mode in ('15m','1h','0001','0501'):self.assertTrue(auto.due(mode,{},now,False,DAY))
        self.assertFalse(auto.due('0501',{},now.replace(hour=4),False,DAY))
        self.assertFalse(auto.due('0001',{'day':DAY},now,False,DAY))
    def test_menu_technical_default_off_and_explicit_toggle(self):
        import google_technical as tech
        with patch.object(bot,'STORE',self.store),patch.object(bot,'OWNER_ID',CID),patch.object(bot,'TG',FakeTG()),patch.object(bot.MEGA,'mark_dirty'):
            self.assertEqual(auto.settings(bot,CID),(True,'change'))
            self.assertFalse(tech.enabled(bot,CID))
            self.assertTrue(gm.handle(bot,CID,CID,tech.HOME));self.assertEqual(self.store.panel(CID)['view_screen'],'google_technical')
            self.assertTrue(gm.handle(bot,CID,CID,tech.ENABLE));self.assertTrue(tech.enabled(bot,CID))
            self.assertEqual(auto.settings(bot,CID),(True,'change'))
            gm.handle(bot,CID,CID,tech.DISABLE);self.assertFalse(tech.enabled(bot,CID))
            self.assertEqual(auto.settings(bot,CID),(True,'change'))
    def test_all_and_week_sync_independent_of_disabled_tech(self):
        import google_technical as tech
        self.add();auto.SESSIONS.clear();auto.STATUS.clear();auto.REQUESTS.clear();auto.ALL_REQUESTS.clear()
        with patch.object(bot,'STORE',self.store),patch.object(bot,'OWNER_ID',CID),patch.object(gm,'target',return_value=SID),patch.object(gs,'Client',return_value=self.remote),patch.object(live,'sync_week',return_value=[]) as week:
            auto.sync_chat(bot,CID,SID);week.assert_called();self.assertEqual(self.pending(),0)
            self.assertTrue(any('Вся база' in g['title'] for g in self.remote.sheets.values()))
            self.assertFalse(tech.enabled(bot,CID))
            self.assertFalse(any('TECH' in g['title'] for g in self.remote.sheets.values()))
        auto.SESSIONS.clear()

if __name__=='__main__':unittest.main()
