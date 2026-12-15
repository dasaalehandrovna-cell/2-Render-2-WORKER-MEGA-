import asyncio
import shutil
from threading import Event
import pytest
import bot, mini_app
from finance_parser import Transaction
from test_mini_2782 import local, U, G, D, DAY
from test_mini_2787 import shared, api, VIEW, ADMIN
from test_mini_2785 import archive


def test_cancel_all_only_unclaimed_own_chat(local):
    s,_,_=local;bot.tenant_rules(U).remember(U,'owner','private')
    s.add_transaction(U,'keep',DAY,Transaction(50,'ARS','keep',False),0)
    root=mini_app._restore_root(bot)
    names=[f'{U}_{U}_{"a"*32}',f'{U}_{U}_{"b"*32}',f'{U}_{G}_{"c"*32}',f'987_{U}_{"d"*32}',f'direct_{U}_{U}_{"e"*32}',f'{U}_{U}_unrelated']
    for n in names:(root/n).mkdir();(root/n/'upload.zip').write_bytes(b'test')
    assert api(U,'restore_cancel_all',U)['cancelled']==2
    assert sorted(x.name for x in root.iterdir())==sorted(names[2:])
    assert api(U,'restore_cancel_all',U)['cancelled']==0
    assert s.transaction_by_key(U,'keep')


def test_cancel_all_role_and_active_restore(shared):
    s,_,_=shared;root=mini_app._restore_root(bot);stage=root/f'{U}_{G}_{"a"*32}';stage.mkdir()
    for uid in (VIEW,ADMIN):
        with pytest.raises(PermissionError):api(uid,'restore_cancel_all',G)
    bot.RESTORE_BUSY.add(G)
    with pytest.raises(RuntimeError):api(U,'restore_cancel_all',G)
    assert stage.exists();bot.RESTORE_BUSY.clear()
    key=(str(root.resolve()),U,G);mini_app._UPLOAD_CHECKS.add(key)
    try:
        with pytest.raises(ValueError,match='ещё выполняется'):api(U,'restore_cancel_all',G)
        assert stage.exists()
    finally:mini_app._UPLOAD_CHECKS.discard(key)
    assert api(U,'restore_cancel_all',G)['cancelled']==1


def test_new_upload_supersedes_old_and_can_cancel_after_reopen(local,tmp_path,monkeypatch):
    from aiohttp import web
    from aiohttp.test_utils import TestClient,TestServer
    from test_mini_app_2771 import sign,TOKEN
    s,_,_=local;bot.tenant_rules(U).remember(U,'owner','private')
    s.add_transaction(U,'keep',DAY,Transaction(50,'ARS','keep',False),0)
    stage,f=archive(tmp_path,s);payload=f.read_bytes();shutil.rmtree(stage)
    root=mini_app._restore_root(bot)
    for ch in ('a','b'):(root/f'{U}_{U}_{ch*32}').mkdir()
    other=root/f'{U}_{G}_{"c"*32}';other.mkdir()
    ready=Event();ready.set();monkeypatch.setattr(bot,'BOOT_READY',ready)
    monkeypatch.setattr(bot,'PUBLIC_URL','https://example.com');monkeypatch.setattr(bot,'BOT_TOKEN',TOKEN)
    async def run():
        async def handler(r):return await mini_app.dispatch(bot,r)
        app=web.Application();app.router.add_route('*','/mini{tail:.*}',handler)
        async with TestClient(TestServer(app)) as c:
            headers={'Content-Type':'application/zip','X-File-Name':'business.zip','X-Chat-Id':str(U),'X-Restore-Mode':'selected','Authorization':'tma '+sign(U)}
            for i in range(4):
                r=await c.post('/mini/upload',data=payload,headers=headers);j=await r.json();assert r.status==200,j
                assert j['selected_allowed'] and len(list(root.glob(f'{U}_{U}_*')))==1
                if i==0:first=j
            form=mini_app.form_begin(bot,U,U,'restore')
            r=await c.post('/mini/api',json={**first,'action':'restore_direct_selected','chat':str(U),'form_expires':form['expires'],'form_ticket':form['form_ticket']},headers={'Authorization':'tma '+sign(U)})
            assert r.status==400,await r.json()
            r=await c.post('/mini/api',json={'action':'restore_cancel_all','chat':str(U)},headers={'Authorization':'tma '+sign(U)});j=await r.json();assert r.status==200 and j['cancelled']==1,j
            assert not list(root.glob(f'{U}_{U}_*')) and other.exists()
    asyncio.run(run());assert s.transaction_by_key(U,'keep') and not s.transaction_by_key(U,'new')
