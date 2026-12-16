import time
from unittest.mock import Mock
import bot, mini_app, forwarding_sql
from test_mini_2782 import local,U,G,D,DAY,message,send
from test_mini_2787 import api
from test_mini_2798 import prepare,OLD


def test_shared_pair_explicit_settings_use_effective_source(local):
    _,_,_=local;r=bot.system_routes();peer=U+1
    r.remember(U,'owner','private');r.catalog_seen(peer,'peer','private');r.catalog_seen(G,'group','supergroup')
    r.set_setting(U,'additional_owner_id',str(peer));r.set_unified_owner(peer,True)
    api(U,'forward_set',U,source=G,target=peer,kind='finance',enabled=True)
    assert r.get_route(G,U)['finance_enabled']==1 and r.get_route(G,peer)['finance_enabled']==0
    result=api(U,'forward',U,source=G,target=peer)
    assert result['route']['finance_enabled']==1 and result['effective']['finance_mirror']==1
    assert result['config_pair']==[str(G),str(U)]
    api(U,'forward_set',U,source=peer,target=G,kind='normal',enabled=True)
    assert any(x['dest_chat']==G for x in bot.unified_routes(peer))


def test_real_async_forward_worker_and_history(local,monkeypatch):
    s,_,_=local;r=bot.system_routes();r.remember(U,'owner','private');r.catalog_seen(G,'source','supergroup');r.catalog_seen(D,'dest','supergroup');r.set_route(G,D,'normal',True)
    tg=Mock();tg.call.return_value={'message_id':123};monkeypatch.setattr(bot,'TG',tg);monkeypatch.setattr(bot,'_background_group_claim',Mock())
    monkeypatch.setattr(forwarding_sql,'capacity_available',lambda:True)
    # No substitution for schedule, deliver, or chat_engine. Real background worker.
    send(message('📁 обычное сообщение',101,G,U))
    until=time.monotonic()+5
    while time.monotonic()<until:
        rows=r.route_history(G,D)
        if rows and rows[0]['status']=='sent':break
        time.sleep(.03)
    assert rows[0]['status']=='sent';assert rows[0]['dest_message']==123
    tg.call.assert_called_once_with('copyMessage',{'chat_id':D,'from_chat_id':G,'message_id':101},timeout=15)
    assert api(U,'forward',U,source=G,target=D)['history'][0]['status']=='sent'
    assert not s.transaction_by_key(G,f'tg:{G}:101')


def test_route_restore_preserves_live_delivery_history(local,tmp_path,monkeypatch):
    s,r,f=prepare(local,tmp_path,reminders=False)
    with r.connection(G) as db:db.execute("INSERT INTO deliveries(source_message,dest_chat,status,delivery_uid) VALUES(42,?,'sent','existing')",(D,))
    p=mini_app.restore_preview(bot,U,G,'a'*32,f)
    api(U,'restore_direct_selected',G,**p,source_chat=str(OLD),restore_modules=['forwarding'])
    assert r.route_history(G,D)[0]['source_message']==42
    assert not r.deliveries(G,9)


def test_private_recipient_archive_verification(local,tmp_path,monkeypatch):
    _,_,_=local;r=bot.system_routes();r.remember(U,'owner','private');other=U+27
    from forwarding_sql import ForwardStore
    f=ForwardStore(tmp_path/'source',U);f.set_route(G,other,'normal',True)
    tg=Mock();tg.call.return_value={'id':other,'type':'private','first_name':'Test'}
    monkeypatch.setattr(bot,'TG',tg);monkeypatch.setattr(bot,'BOT_TOKEN','123:test')
    allowed=mini_app.check_restore_route_targets(bot,U,G,D,[f._path(G)],set())
    assert allowed=={other} and r.registered(other)
    tg.call.assert_called_once_with('getChat',{'chat_id':other},timeout=5)
