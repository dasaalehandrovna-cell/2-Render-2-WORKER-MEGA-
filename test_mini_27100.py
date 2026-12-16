import asyncio
from threading import Event
from unittest.mock import Mock
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
import bot, mini_app
from test_mini_2782 import local,U,G,D,DAY
from test_mini_2797 import prepare
from test_mini_app_2771 import sign,TOKEN


def test_preflight_http_diagnostic_and_retry(local,tmp_path,monkeypatch):
    s,_,_=local
    remote=Mock(side_effect=[ValueError('Napominalka rejected recipients'),{}, {'records':1,'targets':1}])
    monkeypatch.setattr(mini_app,'restore_reminders_remote',remote)
    ready=Event();ready.set();monkeypatch.setattr(bot,'BOOT_READY',ready)
    monkeypatch.setattr(bot,'PUBLIC_URL','https://example.com');monkeypatch.setattr(bot,'BOT_TOKEN',TOKEN)
    p=prepare(s,tmp_path)
    form=mini_app.form_begin(bot,U,G,'restore')
    body={k:p[k] for k in ('token','digest','expires','ticket','eligible','archive_digest','full_ticket')}
    body.update(action='restore_direct_selected',chat=G,currency='ARS',day=DAY,source_chat=str(G),form_ticket=form['form_ticket'],form_expires=form['expires'])
    async def run():
        async def handler(r):return await mini_app.dispatch(bot,r)
        app=web.Application();app.router.add_post('/mini/api',handler)
        async with TestClient(TestServer(app)) as client:
            headers={'Authorization':'tma '+sign(U)}
            r=await client.post('/mini/api',json=body,headers=headers);result=await r.json()
            assert r.status==400,result
            assert result['restore']['phase']=='reminder_preflight' and result['restore']['retry_archive']
            assert result['restore']['committed']==0 and str(G) in result['error']
            assert s.transaction_by_key(G,'old') and not s.transaction_by_key(G,'new')
            r=await client.post('/mini/api',json=body,headers=headers);result=await r.json()
            assert r.status==200,result
            assert result['reminder_status']=='restored' and result['selected_chat']==str(G)
    asyncio.run(run())
    assert s.transaction_by_key(G,'new') and s.transaction_by_key(U,'keep') and remote.call_count==3
