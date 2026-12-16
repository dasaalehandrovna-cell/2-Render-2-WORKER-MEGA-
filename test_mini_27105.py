from unittest.mock import Mock
import bot,mini_app,reminder_bridge
from test_mini_2782 import local,U,G,D,DAY,message,send
from test_mini_2787 import api
from test_mini_27103 import telegram
from tenant_auth import set_group_role


def test_external_finance_source_and_edit(local,monkeypatch,caplog):
    s,_,_=local;r=bot.system_routes();r.remember(U,'owner','private');bot.tenant_directory().claim(G,U,r);r.remember(G,'FO','supergroup')
    monkeypatch.setattr(bot,'BOT_TOKEN','123:test');caplog.set_level('INFO')
    msg=message('-50 ARS тест',1,G,555,**{'from':{'id':555,'is_bot':True}})
    send(msg);assert not s.transaction_by_key(G,f'tg:{G}:1')
    assert 'decision=bot_input_disabled' in caplog.text
    api(U,'forward_set',U,source=G,target=U,kind='bots',enabled=True)
    send(msg);send(msg);assert s.transaction_by_key(G,f'tg:{G}:1')['amount_minor']==-5000
    assert api(U,'day',G)['count']==1 and 'decision=recorded' in caplog.text
    bot._handle_update({'edited_message':{**msg,'text':'-70 ARS тест'}})
    assert s.transaction_by_key(G,f'tg:{G}:1')['amount_minor']==-7000
    bot._handle_update({'edited_message':{**msg,'text':'без суммы'}})
    assert not s.transaction_by_key(G,f'tg:{G}:1')
    send(message('-100 ARS',2,G,123,**{'from':{'id':123,'is_bot':True}}));assert not s.transaction_by_key(G,f'tg:{G}:2')
    send(message('-20 ARS',3,G,555,sender_chat={'id':G,'type':'supergroup'}));assert s.transaction_by_key(G,f'tg:{G}:3')['amount_minor']==-2000
    send(message('-20 ARS',4,G,555,sender_chat={'id':D,'type':'channel'}));assert not s.transaction_by_key(G,f'tg:{G}:4')
    r.set_setting(G,'finance_mode','off');send({**msg,'message_id':5});assert not s.transaction_by_key(G,f'tg:{G}:5')
    r.set_setting(G,'finance_mode','visible');r.set_setting(G,'mini_group:telegram_input','0');send({**msg,'message_id':6});assert not s.transaction_by_key(G,f'tg:{G}:6')
    r.set_setting(G,'mini_group:telegram_input','1');r.suspend(G,'owner_not_admin');send({**msg,'message_id':7});assert not s.transaction_by_key(G,f'tg:{G}:7')


def test_bot_finance_with_route_is_not_double_counted(local,monkeypatch):
    from forwarding_sql import ForwardEngine
    s,_,_=local;r=bot.system_routes();r.remember(U,'owner','private');bot.tenant_directory().claim(G,U,r);r.remember(G,'FO','supergroup');r.set_route(G,U,'finance',True);r.set_setting(G,'forward_bot_messages','1')
    tg=Mock();tg.call.return_value={'message_id':123};engine=ForwardEngine(r,s,tg)
    def schedule(msg,txs,day,*,routes):
        for route in routes:engine.deliver(msg,route,txs,day)
    monkeypatch.setattr(engine,'schedule',schedule);monkeypatch.setattr(bot,'chat_engine',lambda cid:engine)
    msg=message('-25 USD',8,G,555,**{'from':{'id':555,'is_bot':True}});send(msg);send(msg)
    row=s.transaction_by_key(G,f'tg:{G}:8');copy=s.transaction_by_key(U,f'fwd:{G}:8:{U}')
    assert row and copy and copy['origin_uid']==row['uid'] and row['amount_minor']==copy['amount_minor']==-2500
    assert tg.call.call_count==1


def test_catalog_only_bound_group_reconciles_and_all_lists(local,monkeypatch):
    _,_,_=local;r=bot.system_routes();r.remember(U,'owner','private');bot.tenant_directory().claim(G,U,r);r.catalog_seen(G,'FO','supergroup')
    assert r.registered(G) and not r.legacy_registered(G)
    monkeypatch.setattr(bot,'TG',telegram());api(U,'chat_audit',U)
    assert r.legacy_registered(G)
    assert str(G) in {x['id'] for x in api(U,'chats',U)['chats']}
    assert str(G) in {x['id'] for x in api(U,'forward',U)['chats']}
    assert G in {x['id'] for x in reminder_bridge.target_scope(bot,U,U)}
    outsider=U+25;bot.tenant_rules(outsider).remember(outsider,'outside','private')
    assert str(G) not in {x['id'] for x in api(outsider,'chats',outsider)['chats']}
    r.suspend(G,'owner_not_admin');api(U,'chat_audit',U);assert not mini_app.allowed(bot,U,G)
    assert G not in {x['id'] for x in reminder_bridge.target_scope(bot,U,U)}


def test_returned_archived_group_and_roles(local,monkeypatch):
    _,_,_=local;r=bot.system_routes();r.remember(U,'owner','private');bot.tenant_directory().claim(G,U,r);r.remember(G,'FO','supergroup');r.catalog_seen(G,'FO','supergroup',status='left');r.suspend(G)
    monkeypatch.setattr(bot,'TG',telegram());api(U,'chat_audit',U)
    assert mini_app.allowed(bot,U,G)
    user=U+26;bot.tenant_rules(user).remember(user,'viewer','private');set_group_role(r,G,user,'viewer')
    assert {'id':str(G),'title':'FO','role':'viewer'} in api(user,'chats',user)['chats']
    assert G not in {x['id'] for x in reminder_bridge.target_scope(bot,user,user)}
