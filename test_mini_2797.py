from unittest.mock import Mock
import pytest
import bot, mini_app, restore
from storage import Storage
from finance_parser import Transaction
from test_mini_2782 import local,U,G,D,DAY
from test_mini_2787 import api


def prepare(s,tmp_path):
    rules=bot.tenant_rules(U);rules.remember(U,'owner','private');bot.tenant_directory().claim(G,U,rules);rules.remember(G,'FO','supergroup')
    s.add_transaction(G,'old',DAY,Transaction(20,'ARS','old',False),0)
    s.add_transaction(U,'keep',DAY,Transaction(20,'ARS','keep',False),0)
    src=Storage(tmp_path/'source');src.add_transaction(G,'new',DAY,Transaction(40,'ARS','restored',False),0)
    token='e'*32;stage=mini_app._restore_root(bot)/f'{U}_{G}_{token}';stage.mkdir();f=stage/'upload.zip'
    restore.export_business(src.root,f,[G],reminder_rows=[(G,[])],reminder_status='verified_mega')
    return mini_app.restore_preview(bot,U,G,token,f)


def test_selected_remote_check_then_apply(local,tmp_path,monkeypatch):
    s,_,_=local;p=prepare(s,tmp_path);calls=[]
    def remote(bot,uid,cid,source,*,apply):
        assert uid==U and cid==G and source.name==f'chat_{G}.json'
        assert bool(s.transaction_by_key(G,'new'))==apply
        calls.append(apply);return {'records':2,'targets':3}
    monkeypatch.setattr(mini_app,'restore_reminders_remote',remote)
    result=api(U,'restore_direct_selected',G,**p)
    assert calls==[False,True] and result['reminder_status']=='restored' and result['reminder_records']==2
    assert s.transaction_by_key(U,'keep') and not s.transaction_by_key(G,'old')


def test_remote_preflight_failure_preserves_local(local,tmp_path,monkeypatch):
    s,_,_=local;p=prepare(s,tmp_path)
    monkeypatch.setattr(mini_app,'restore_reminders_remote',Mock(side_effect=ValueError('unsupported')))
    with pytest.raises(ValueError,match='unsupported'):api(U,'restore_direct_selected',G,**p)
    assert s.transaction_by_key(G,'old') and not s.transaction_by_key(G,'new')


def test_remote_apply_failure_explicit_partial(local,tmp_path,monkeypatch):
    s,_,_=local;p=prepare(s,tmp_path)
    monkeypatch.setattr(mini_app,'restore_reminders_remote',Mock(side_effect=[{},RuntimeError('unconfirmed')]))
    result=api(U,'restore_direct_selected',G,**p)
    assert result['reminder_status']=='unconfirmed' and s.transaction_by_key(G,'new')
