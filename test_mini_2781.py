import re, shlex, ast
from pathlib import Path
from contextlib import closing
from datetime import datetime
from unittest.mock import patch, Mock
import pytest
import google_sheets as gs, google_live as live, google_weekly as w, google_auto as auto, mini_diag as diag
import bot, google_menu as gm
from storage import Storage
from finance_parser import Transaction
from test_google_live_2724 import FakeSheets,CID,SID

A='2026-12-03'
class Direct(FakeSheets):
    def grid_read(self,sid,gid,ranges=None):
        self.calls.append(('grid_read',gid))
        if gid not in self.sheets:return None
        g=self.sheets[gid];props={k:v for k,v in g.items() if k not in ('data','notes')};data=[]
        for rg in ranges or [{}]:
            r0=rg.get('startRowIndex',0);r1=rg.get('endRowIndex',g['gridProperties']['rowCount']);c0=rg.get('startColumnIndex',0);c1=rg.get('endColumnIndex',g['gridProperties']['columnCount']);rows=[]
            for r in range(r0,r1):
                vals=[]
                for c in range(c0,c1):
                    v=g['data'].get((r+1,c),'');vals.append({'userEnteredValue':{'numberValue' if isinstance(v,(int,float)) else 'stringValue':v}} if v!='' else {})
                rows.append({'values':vals})
            data.append({'startRow':r0,'startColumn':c0,'rowData':rows})
        return {'properties':props,'data':data}

def test_native_grid_idle_rename(tmp_path):
    s=Storage(tmp_path);r=Direct();s.add_transaction(CID,'a',A,Transaction(-100,'ARS','sample',False),1)
    url=w.sync_week(r,s,CID,SID,A,lambda:None,{})[0];gid=int(url.rsplit('=',1)[1]);r.calls.clear();r.writes.clear()
    assert w.sync_week(r,s,CID,SID,A,lambda:None,{})[0]==url
    assert r.calls==[('grid_read',gid)] and not r.writes
    r.sheets[gid]['title']='renamed';assert w.sync_week(r,s,CID,SID,A,lambda:None,{})[0]==url
    assert len(r.sheets)==1

def test_explicit_repair_and_foreign_protection(tmp_path):
    s=Storage(tmp_path);r=Direct();url=w.sync_week(r,s,CID,SID,A,lambda:None,{})[0];gid=int(url.rsplit('=',1)[1]);g=r.sheets[gid];g['data'][2,0]='broken';g['data'][3,2]='manual evidence'
    new=w.repair_week(r,s,CID,SID,A,lambda:None,str(CID))[0];ng=int(new.rsplit('=',1)[1]);assert ng!=gid and len(r.sheets)==2 and g['data'][3,2]=='manual evidence'
    assert g['data'][1,0].startswith('Pereprava archived ')
    r.sheets[ng]['data'][1,0]='foreign';r.writes.clear()
    with pytest.raises(gs.GoogleError):w.repair_week(r,s,CID,SID,A,lambda:None,str(CID))
    assert not r.writes

def test_recover_atomic_archive_after_unknown_write(tmp_path):
    s=Storage(tmp_path);r=Direct();url=w.sync_week(r,s,CID,SID,A,lambda:None,{})[0];gid=int(url.rsplit('=',1)[1]);r.sheets[gid]['data'][2,0]='broken';r.fail_after=True
    with pytest.raises(gs.GoogleError):w.repair_week(r,s,CID,SID,A,lambda:None,str(CID))
    new=w.sync_week(r,s,CID,SID,A,lambda:None,{})[0];assert new!=url and len(r.sheets)==2

def test_scheduler_persisted_idle(tmp_path):
    s=Storage(tmp_path);r=Direct();auto.SESSIONS.clear();auto.ALL_SESSIONS.clear();auto.REQUESTS.clear()
    with patch.object(bot,'STORE',s),patch.object(bot,'OWNER_ID',CID),patch.object(gm,'target',return_value=SID),patch.object(gs,'Client',return_value=r),patch.object(gm,'mode_enabled',side_effect=lambda b,c,n:n==2),patch.object(gm,'_notify'):
        auto.sync_chat(bot,CID,SID,'week');assert len(r.sheets)==1
        auto.SESSIONS.clear();r.calls.clear();r.writes.clear();auto.sync_chat(bot,CID,SID,'week');assert not r.calls
    auto.SESSIONS.clear()

def test_wake_after_commit_not_rollback(tmp_path):
    s=Storage(tmp_path)
    with closing(s.connect(CID)) as db, patch.object(auto,'wake') as wake:
        db.execute('BEGIN');db.execute("INSERT INTO finance_currencies(currency) VALUES('EUR')");assert not wake.called
        db.rollback();assert not wake.called
        db.execute('BEGIN');db.execute("INSERT INTO finance_currencies(currency) VALUES('EUR')");assert not wake.called
        db.commit();wake.assert_called_once()

def test_transport_retry_rules_and_bounded_diagnostics():
    t=Mock();t.request.side_effect=[OSError('offline'),(200,b'{}')];assert gs._request(gs.API+SID,transport=t)=={};assert t.request.call_count==2
    t=Mock();t.request.side_effect=OSError('offline')
    with pytest.raises(gs.GoogleError) as e:gs._request(gs.API+SID+':batchUpdate',b'{}',transport=t)
    assert e.value.ambiguous and t.request.call_count==1
    diag.set_mode('NORMAL');diag.set_mode('FULL',5);assert diag.mode()=='FULL';diag.set_mode('SMART')
    with pytest.raises(ValueError):diag.set_mode('FULL',99)
    for i in range(400):diag.sample('sql',1)
    assert diag.status()['samples']['sql']['n']==256

def test_runtime_allowlist():
    root=Path(__file__).parent;d=(root/'Dockerfile').read_text().replace('\\\n',' ');names=set(shlex.split(next(l for l in d.splitlines() if l.startswith('COPY ')))[1:-1]);runtime={p.name for p in root.glob('*.py') if not p.name.startswith(('test_','fake_'))};assert names==runtime|{'requirements.txt'}
    rules=set((root/'.dockerignore').read_text().splitlines());assert all('!'+n in rules for n in names)
    for p in root.glob('*.py'):ast.parse(p.read_text(),feature_version=(3,11))
