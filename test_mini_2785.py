from unittest.mock import Mock
from contextlib import closing
import pytest
import bot, mini_app, restore
from storage import Storage
from finance_parser import Transaction
from forwarding_sql import ForwardStore
from test_mini_2782 import local, U, G, D, DAY
from test_mini_2783 import api


def archive(tmp_path,s,owner=U,token='d'*32):
    src=Storage(tmp_path/'source');src.add_transaction(G,'restored',DAY,Transaction(-777,'USD','archive',False),0)
    src.add_transaction(U,'new',DAY,Transaction(250,'ARS','archive',False),0)
    r=ForwardStore(src.root,U);r.remember(G,'Restored group','supergroup');r.set_route(G,U,'finance',True)
    with r.connection(G) as db:db.execute("INSERT INTO settings VALUES('tenant_owner_id',?)",(str(U),))
    r.set_setting(U,'google_spreadsheet_id','old_spreadsheet_1234567890123456')
    stage=mini_app._restore_root(bot)/f'{owner}_{owner}_{token}';stage.mkdir();f=stage/'upload.zip'
    restore.export_business(src.root,f,[U,G]);return stage,f


def test_owner_direct_replaces_unknown_group(local,tmp_path,monkeypatch):
    s,_,_=local;s.add_transaction(U,'old',DAY,Transaction(-100,'ARS','old',False),0)
    s.add_transaction(D,'outside',DAY,Transaction(99,'ARS','outside',False),0)
    rules=bot.system_routes();rules.remember(U,'owner','private');rules.set_setting(U,'google_spreadsheet_id','live_spreadsheet_1234567890123456')
    tg=Mock();tg.send_document_from_path.return_value={'message_id':1};monkeypatch.setattr(bot,'TG',tg)
    stage,f=archive(tmp_path,s)
    assert not bot.can_manage(G,U,'group')
    p=mini_app.restore_preview(bot,U,U,'d'*32,f);assert p['direct_allowed'] and str(G) in p['chat_ids'] and p['records']==2
    result=api('restore_direct',**p)
    assert result['modules']>=4 and result['backup_saved'] and not result['backup_sent']
    assert (s.root/'_mini_restore_backups'/result['backup_name']).is_file()
    assert s.transaction_by_key(U,'new')['amount_minor']==250 and not s.transaction_by_key(U,'old')
    assert s.transaction_by_key(G,'restored')['amount_minor']==-777
    assert s.transaction_by_key(D,'outside')['amount_minor']==99
    assert rules.get_route(G,U)['finance_enabled']==1
    assert rules.get_setting(U,'google_spreadsheet_id')=='live_spreadsheet_1234567890123456'
    assert bot.can_manage(G,U,'group')
    assert not stage.exists() and not bot.RESTORE_BUSY and not bot.RESTORE_ACTIVE_JOBS
    with pytest.raises(ValueError):api('restore_direct',**p)


def test_nonowner_cannot_bypass(local,tmp_path):
    s,_,_=local;other=777;bot.tenant_rules(other).remember(other,'other','private')
    stage,f=archive(tmp_path,s,other)
    with pytest.raises(PermissionError,match='чужие'):mini_app.restore_preview(bot,other,other,'d'*32,f)
    assert not stage.exists()


def test_direct_no_longer_requires_telegram_ack(local,tmp_path,monkeypatch):
    s,_,_=local;s.add_transaction(U,'old',DAY,Transaction(-100,'ARS','old',False),0)
    tg=Mock();tg.send_document_from_path.return_value=None;monkeypatch.setattr(bot,'TG',tg)
    stage,f=archive(tmp_path,s);p=mini_app.restore_preview(bot,U,U,'d'*32,f)
    result=api('restore_direct',**p)
    assert result['backup_saved'] and not result['backup_sent']
    assert not s.transaction_by_key(U,'old') and s.transaction_by_key(U,'new')
    assert s.transaction_by_key(G,'restored') and not bot.RESTORE_BUSY
    tg.send_document_from_path.assert_not_called()


def test_signed_direct_ticket_cannot_be_reused_with_altered_digest(local,tmp_path):
    s,_,_=local;stage,f=archive(tmp_path,s);p=mini_app.restore_preview(bot,U,U,'d'*32,f)
    with pytest.raises(ValueError):api('restore_direct',**{**p,'archive_digest':'0'*64})
    assert stage.exists() and not s.transaction_by_key(U,'new')
    api('restore_cancel',**p)
