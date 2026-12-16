from pathlib import Path
from unittest.mock import Mock
import pytest
import bot, mini_app, restore
from finance_parser import Transaction
from test_mini_2782 import local,U,G,D,DAY
from test_mini_2785 import archive


def confirm_full(bot,uid,cid,token,source):
    p=mini_app.restore_uploaded_business(bot,uid,cid,token,source)
    if not p['direct_allowed']:return p
    result=mini_app.directive_restore(bot,uid,cid,source.parent,p['archive_digest'],token)
    return {**result,'restored':True,'records':p['records'],'chat_count':p['chat_count']}


def test_upload_direct_without_confirmation_or_telegram(local,tmp_path,monkeypatch):
    s,_,_=local
    s.add_transaction(U,'old',DAY,Transaction(-100,'ARS','old',False),0)
    s.add_transaction(D,'outside',DAY,Transaction(1,'ARS','outside',False),0)
    tg=Mock();tg.send_document_from_path.side_effect=RuntimeError('offline');monkeypatch.setattr(bot,'TG',tg)
    stage,f=archive(tmp_path,s)
    result=confirm_full(bot,U,U,'d'*32,f)
    assert result['restored'] and result['backup_saved'] and result['chat_count']==2
    assert not s.transaction_by_key(U,'old') and s.transaction_by_key(U,'new')
    assert s.transaction_by_key(G,'restored') and s.transaction_by_key(D,'outside')
    backup=Path(s.root)/'_mini_restore_backups'/result['backup_name']
    restore.import_full(backup,tmp_path/'rollback_verified')
    assert not stage.exists() and not bot.RESTORE_BUSY
    tg.send_document_from_path.assert_not_called()


def test_upload_from_authorized_group(local,tmp_path):
    s,_,_=local;rules=bot.tenant_rules(U);rules.remember(U,'owner','private')
    bot.tenant_directory().claim(D,U,rules);rules.remember(D,'selected','supergroup')
    stage,f=archive(tmp_path,s);new=stage.parent/f'{U}_{D}_{"d"*32}';stage.rename(new)
    result=confirm_full(bot,U,D,'d'*32,new/'upload.zip')
    assert result['restored'] and s.transaction_by_key(G,'restored')


def test_upload_nonowner_cannot_replace_other_chats(local,tmp_path):
    s,_,_=local;other=777;bot.tenant_rules(other).remember(other,'other','private')
    stage,f=archive(tmp_path,s,other)
    with pytest.raises(PermissionError):confirm_full(bot,other,other,'d'*32,f)
    assert not s.transaction_by_key(G,'restored')


def test_local_backup_failure_leaves_ledger_unchanged(local,tmp_path,monkeypatch):
    s,_,_=local;s.add_transaction(U,'old',DAY,Transaction(-100,'ARS','old',False),0)
    stage,f=archive(tmp_path,s)
    monkeypatch.setattr(restore,'export_business',Mock(side_effect=OSError('disk full')))
    with pytest.raises(OSError):confirm_full(bot,U,U,'d'*32,f)
    assert s.transaction_by_key(U,'old') and not s.transaction_by_key(U,'new') and not bot.RESTORE_BUSY


def test_additional_system_owner_can_restore(local,tmp_path):
    s,_,_=local;other=777;bot.system_routes().set_setting(U,'additional_owner_id',str(other))
    bot.tenant_rules(other).remember(other,'owner','private')
    assert bot.system_owner(other)
    stage,f=archive(tmp_path,s,other)
    result=confirm_full(bot,other,other,'d'*32,f)
    assert result['restored'] and s.transaction_by_key(G,'restored')
    assert bot.system_owner(other)


def test_http_upload_only_previews_without_second_request(local,tmp_path,monkeypatch):
    import asyncio
    from threading import Event
    from aiohttp import web
    from aiohttp.test_utils import TestClient,TestServer
    from test_mini_app_2771 import sign,TOKEN
    s,_,_=local;bot.tenant_rules(U).remember(U,'owner','private')
    stage,f=archive(tmp_path,s);payload=f.read_bytes()
    import shutil
    shutil.rmtree(stage)
    ready=Event();ready.set();monkeypatch.setattr(bot,'BOOT_READY',ready)
    monkeypatch.setattr(bot,'PUBLIC_URL','https://example.com');monkeypatch.setattr(bot,'BOT_TOKEN',TOKEN)
    async def run():
        async def handler(r):return await mini_app.dispatch(bot,r)
        app=web.Application();app.router.add_route('*','/mini{tail:.*}',handler)
        async with TestClient(TestServer(app)) as c:
            r=await c.post('/mini/upload',data=payload,headers={'Content-Type':'application/zip','X-File-Name':'business.zip','X-Chat-Id':str(U),'Authorization':'tma '+sign(U)})
            result=await r.json();assert r.status==200,result
            assert not result.get('restored') and 'ticket' in result
            assert not s.transaction_by_key(G,'restored')
    asyncio.run(run());assert not s.transaction_by_key(G,'restored')
