import json
from contextlib import closing
from unittest.mock import patch
import urllib.error
import pytest
import google_sheets as gs, google_live as live, google_weekly as weekly
from storage import Storage
from finance_parser import Transaction
from test_google_live_2724 import FakeSheets,CID,SID


def test_stable_id_rename_and_recreate(tmp_path):
    store=Storage(tmp_path);client=FakeSheets();a='2026-12-03'
    def sync():return live.sync_week(client,store,CID,SID,a,lambda:None,{})[0]
    link=sync();gid=int(link.rsplit('=',1)[1]);client.sheets[gid]['title']='manual rename'
    assert sync()==link and len(client.sheets)==1
    del client.sheets[gid]
    new=sync();assert new!=link and len(client.sheets)==1
    new_gid=int(new.rsplit('=',1)[1]);client.sheets[new_gid]['data'][1,0]='foreign'
    with pytest.raises(gs.GoogleError):sync()


def test_ordinary_schema_compatibility(tmp_path):
    store=Storage(tmp_path)
    with closing(store.connect(CID)) as db:
        db.execute('ALTER TABLE google_week_dirty ADD COLUMN checked_version INTEGER NOT NULL DEFAULT 0')
        db.execute('INSERT INTO google_live_control VALUES(1,1)')
    store.add_transaction(CID,'compat','2026-12-04',Transaction(100,'ARS','test',False),1)
    assert live.binding(store,CID,SID,str(CID),'x') is None
    live.bind(store,CID,SID,str(CID),'x',22)
    assert live.binding(store,CID,SID,str(CID),'x')==22
    with closing(store.connect(CID)) as db:assert db.execute('SELECT version FROM google_week_dirty').fetchone()[0]==1


def test_global_scale(tmp_path):
    store=Storage(tmp_path);store.set_google_display(CID,'google_thousands',1,'2026-12-03')
    assert store.google_display(CID,'2026-11-26')[0] is True
    store.set_google_display(CID,'google_thousands',0)
    assert store.google_display(CID,'2026-12-03')[0] is False


def test_write_unknown_not_retried():
    with patch.object(gs.urllib.request,'urlopen',side_effect=OSError('network')) as f:
        with pytest.raises(gs.GoogleError) as e:gs._request(gs.API+SID+':batchUpdate',b'{}')
        assert e.value.ambiguous and f.call_count==1


def test_read_retries_once():
    with patch.object(gs.urllib.request,'urlopen',side_effect=OSError('network')) as f:
        with pytest.raises(gs.GoogleError) as e:gs._request(gs.API+SID)
        assert not e.value.ambiguous and f.call_count==2
