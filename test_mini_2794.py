import asyncio
from threading import Event
from unittest.mock import Mock
import pytest
import bot, mini_app, restore
from finance_parser import Transaction
from test_mini_2782 import local, U, G, D, DAY
from test_mini_2787 import api
from test_mini_2785 import archive


def test_full_preview_from_group_then_all_modules(local,tmp_path,monkeypatch):
    from aiohttp import web
    from aiohttp.test_utils import TestClient,TestServer
    from test_mini_app_2771 import sign,TOKEN
    s,_,_=local;rules=bot.tenant_rules(U);rules.remember(U,'owner','private');bot.tenant_directory().claim(G,U,rules);rules.remember(G,'Group','supergroup')
    s.add_transaction(U,'old',DAY,Transaction(20,'ARS','old',False),0)
    s.add_transaction(D,'outside',DAY,Transaction(20,'ARS','outside',False),0)
    stage,f=archive(tmp_path,s);payload=f.read_bytes();import shutil;shutil.rmtree(stage)
    ready=Event();ready.set();monkeypatch.setattr(bot,'BOOT_READY',ready);monkeypatch.setattr(bot,'PUBLIC_URL','https://example.com');monkeypatch.setattr(bot,'BOT_TOKEN',TOKEN)
    async def run():
        async def handler(r):return await mini_app.dispatch(bot,r)
        app=web.Application();app.router.add_route('*','/mini{tail:.*}',handler)
        async with TestClient(TestServer(app)) as c:
            headers={'Content-Type':'application/zip','X-File-Name':'business.zip','X-Chat-Id':str(G),'X-Restore-Mode':'full_preview','Authorization':'tma '+sign(U)}
            r=await c.post('/mini/upload',data=payload,headers=headers);p=await r.json();assert r.status==200,p
            assert p['records']==2 and p['selected_records']==1 and p['chat_count']==2 and p['sqlite_modules']>=4 and not p.get('restored')
            assert {x['id']:x['records'] for x in p['archive_chats']}=={str(G):1,str(U):1}
            assert s.transaction_by_key(U,'old') and not s.transaction_by_key(G,'restored')
            form=mini_app.form_begin(bot,U,G,'restore');r=await c.post('/mini/api',json={**p,'action':'restore_direct','chat':str(G),'form_expires':form['expires'],'form_ticket':form['form_ticket']},headers={'Authorization':'tma '+sign(U)})
            j=await r.json();assert r.status==200,j;assert j['records']==2 and j['modules']==p['sqlite_modules'] and j['chat_count']==2
    asyncio.run(run());assert s.transaction_by_key(U,'new') and s.transaction_by_key(G,'restored') and s.transaction_by_key(D,'outside') and not s.transaction_by_key(U,'old')


def test_audit_known_membership_readonly(local,monkeypatch):
    s,_,_=local;rules=bot.tenant_rules(U);rules.remember(U,'owner','private');bot.tenant_directory().claim(G,U,rules);rules.remember(G,'active','supergroup');rules.catalog_seen(D,'removed','supergroup');s.add_transaction(-1009999,'archive',DAY,Transaction(20,'ARS','archive',False),0)
    before=rules.known_chats();tg=Mock()
    def call(method,params=None,timeout=None):
        if method=='getMe':return {'id':123,'is_bot':True}
        if method=='getChat':return {'id':params['chat_id']}
        assert method=='getChatMember' and params['user_id']==123
        if params['chat_id']==G:return {'status':'administrator','can_pin_messages':True}
        if params['chat_id']==D:return {'status':'left'}
        raise bot.TelegramError('network timeout')
    tg.call.side_effect=call;monkeypatch.setattr(bot,'TG',tg)
    result=api(U,'chat_audit',U);rows={x['id']:x for x in result['rows']}
    assert rows[str(G)]['status']=='present' and rows[str(G)]['can_pin']
    assert rows[str(D)]['status']=='absent' and rows['-1009999']['status']=='unknown'
    assert rows[str(U)]['status']=='private_known'
    assert rules.known_chats()==before and s.transaction_by_key(-1009999,'archive')
    with pytest.raises(PermissionError):api(777,'chat_audit',777)

