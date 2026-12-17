import pytest
import bot, mini_app
from finance_parser import Transaction
from test_mini_2787 import shared,api,ACC,VIEW,OTHER,U,G,DAY
from test_mini_2782 import local,D
from test_mini_2785 import archive


def test_precision_personal_currency_and_no_data_change(shared):
    s,_,_=shared
    s.add_transaction(G,'usd',DAY,Transaction(12345,'USD','exact',False),0)
    original=api(ACC,'day',currency='USD')['rows']
    assert api(ACC,'mini_view_set',key='currency_decimals',currency='USD',value=False)['appearance']['currency_decimals']=={'USD':False}
    assert api(ACC,'mini_view_set',key='currency_decimals',currency='ARS',value=True)['appearance']['currency_decimals']=={'USD':False,'ARS':True}
    assert api(ACC,'day',currency='USD')['rows']==original
    assert api(VIEW,'day')['appearance']['currency_decimals']=={}
    with pytest.raises(ValueError):api(ACC,'mini_view_set',key='currency_decimals',currency='INVALID',value=False)
    with pytest.raises(ValueError):api(ACC,'mini_view_set',key='currency_decimals',currency='USD',value='false')
    with pytest.raises(PermissionError):api(OTHER,'mini_view_set',key='currency_decimals',currency='USD',value=False)


def test_calendar_current_currency_and_all(shared):
    s,_,_=shared
    s.add_transaction(G,'usd','2026-12-02',Transaction(12345,'USD','exact',False),0)
    s.add_transaction(G,'nov','2026-11-30',Transaction(1,'ARS','nov',False),0)
    assert api(VIEW,'calendar_days',month='2026-12')=={'month':'2026-12','days':['2026-12-02',DAY],'currency_days':[DAY],'activity':{DAY:'expense'}}
    assert api(VIEW,'calendar_days',month='2026-12',currency='USD')['currency_days']==['2026-12-02']
    with pytest.raises(ValueError):api(VIEW,'calendar_days',month='2026-13')
    with pytest.raises(PermissionError):api(OTHER,'calendar_days',month='2026-12')


def test_selected_restore_only_matching_id_preserves_catalog(local,tmp_path):
    s,_,_=local;rules=bot.tenant_rules(U);rules.remember(U,'owner','private');rules.remember(D,'other group','supergroup')
    s.add_transaction(U,'old',DAY,Transaction(-100,'ARS','old',False),0)
    s.add_transaction(G,'other',DAY,Transaction(99,'ARS','other',False),0)
    rules.set_setting(U,'google_spreadsheet_id','live_spreadsheet_1234567890123456');api(U,'mini_view_set',U,key='theme',value='dark')
    stage,f=archive(tmp_path,s)
    p=mini_app.restore_preview(bot,U,U,'d'*32,f)
    assert p['selected_allowed'] and p['selected_records']==1 and p['records']==2
    result=api(U,'restore_direct_selected',U,**p)
    assert result['backup_saved'] and result['mega_snapshot'] and not s.transaction_by_key(U,'old') and s.transaction_by_key(U,'new')
    assert s.transaction_by_key(G,'other') and not s.transaction_by_key(G,'restored')
    assert any(x['chat_id']==D for x in rules.known_chats())
    assert rules.get_setting(U,'google_spreadsheet_id')=='live_spreadsheet_1234567890123456'
    assert api(U,'day',U)['appearance']['theme']=='dark'
    assert not stage.exists()


def test_selected_missing_id_never_maps(local,tmp_path):
    s,_,_=local;rules=bot.tenant_rules(U);rules.remember(U,'owner','private');bot.tenant_directory().claim(D,U,rules);rules.remember(D,'target','supergroup')
    s.add_transaction(D,'keep',DAY,Transaction(50,'ARS','keep',False),0)
    stage,f=archive(tmp_path,s);new=stage.parent/f'{U}_{D}_{"d"*32}';stage.rename(new)
    p=mini_app.restore_preview(bot,U,D,'d'*32,new/'upload.zip');assert not p['selected_allowed']
    with pytest.raises(ValueError,match='нет финансовой базы'):api(U,'restore_direct_selected',D,**p)
    assert s.transaction_by_key(D,'keep') and not s.transaction_by_key(U,'new')


def test_http_selected_upload_only_previews(local,tmp_path,monkeypatch):
    import asyncio,shutil
    from threading import Event
    from aiohttp import web
    from aiohttp.test_utils import TestClient,TestServer
    from test_mini_app_2771 import sign,TOKEN
    s,_,_=local;bot.tenant_rules(U).remember(U,'owner','private')
    s.add_transaction(U,'old',DAY,Transaction(20,'ARS','old',False),0)
    stage,f=archive(tmp_path,s);payload=f.read_bytes();shutil.rmtree(stage)
    ready=Event();ready.set();monkeypatch.setattr(bot,'BOOT_READY',ready)
    monkeypatch.setattr(bot,'PUBLIC_URL','https://example.com');monkeypatch.setattr(bot,'BOT_TOKEN',TOKEN)
    async def run():
        async def handler(r):return await mini_app.dispatch(bot,r)
        app=web.Application();app.router.add_route('*','/mini{tail:.*}',handler)
        async with TestClient(TestServer(app)) as c:
            r=await c.post('/mini/upload',data=payload,headers={'Content-Type':'application/zip','X-File-Name':'business.zip','X-Chat-Id':str(U),'X-Restore-Mode':'selected','Authorization':'tma '+sign(U)})
            result=await r.json();assert r.status==200,result
            assert result['selected_allowed'] and not result.get('restored')
            assert s.transaction_by_key(U,'old') and not s.transaction_by_key(U,'new') and not s.transaction_by_key(G,'restored')
            form=mini_app.form_begin(bot,U,U,'restore');request={**result,'action':'restore_direct_selected','chat':str(U),'form_expires':form['expires'],'form_ticket':form['form_ticket']}
            r=await c.post('/mini/api',json=request,headers={'Authorization':'tma '+sign(U)});result=await r.json();assert r.status==200,result
            assert result['backup_saved']
    asyncio.run(run());assert s.transaction_by_key(U,'new') and not s.transaction_by_key(U,'old') and not s.transaction_by_key(G,'restored')
