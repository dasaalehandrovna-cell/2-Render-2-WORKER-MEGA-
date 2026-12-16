from unittest.mock import Mock
import pytest
import bot,mini_app
from test_mini_2782 import local,U,G,D,DAY,message,send
from test_mini_2787 import api
from test_mini_2798 import prepare,OLD,UNKNOWN
from finance_parser import Transaction


def telegram(bot_id=123,admin=True):
    tg=Mock()
    def call(method,params=None,timeout=None):
        if method=='getMe':return {'id':bot_id}
        if method=='getChat':return {'id':params['chat_id'],'type':'supergroup','title':'Verified'}
        if method=='getChatMember':return {'status':'administrator' if params['user_id']==bot_id or admin else 'member'}
        if method=='copyMessage':return {'message_id':100}
        return True
    tg.call.side_effect=call
    return tg


def test_positive_audit_claims_only_admin_and_reactivates(local,monkeypatch):
    s,_,_=local;rules=bot.system_routes();rules.remember(U,'owner','private')
    s.add_transaction(G,'historic',DAY,Transaction(10,'ARS','old',False),0)
    rules.catalog_seen(D,'Archived','supergroup',status='left');rules.suspend(D)
    tg=telegram();monkeypatch.setattr(bot,'TG',tg)
    result=api(U,'chat_reconcile',U);assert result=={'archived':0,'unknown':0}
    assert rules.registered(G) and rules.registered(D) and bot.chat_owner(G)==U and bot.chat_owner(D)==U
    assert {str(G),str(D)}<={r['id'] for r in api(U,'chats',U)['chats']}
    assert api(U,'chat_archive',U)['rows']==[]
    assert s.transaction_by_key(G,'historic')
    # A configured system owner manages confirmed groups without transferring tenant ownership.
    new=-1007654;rules.catalog_seen(new,'New','supergroup');monkeypatch.setattr(bot,'TG',telegram(admin=False))
    result=api(U,'chat_audit',U);row=next(x for x in result['rows'] if x['id']==str(new))
    assert row['registered'] and row['available_in_app'] and bot.chat_owner(new) is None
    rules.suspend(G,'owner_not_admin');api(U,'chat_audit',U)
    assert mini_app.allowed(bot,U,G)


def test_incoming_chat_is_catalogued_and_owner_can_route(local,monkeypatch):
    s,_,_=local;rules=bot.system_routes();rules.remember(U,'owner','private')
    discovery=Mock();monkeypatch.setattr(bot,'_background_group_claim',discovery)
    send(message('hello',10,G,999));assert rules.registered(G)
    discovery.assert_called_once();assert discovery.call_args.args[:2]==(G,U)
    send(message('hello again',11,G,999));assert discovery.call_count==1
    anonymous=message('anonymous',12,D,999,sender_chat={'id':D,'type':'supergroup'});send(anonymous);assert rules.registered(D)
    chan=-1007856;post=message('channel post',13,chan,999);post['chat']['type']='channel';post.pop('from')
    bot._handle_update({'channel_post':post});assert rules.registered(chan)
    bot.tenant_directory().claim(G,U,rules);rules.remember(G,'Source','supergroup')
    assert api(U,'forward',G,source=G,target=D)['route']=={'normal_enabled':0,'finance_enabled':0}
    api(U,'forward_set',G,source=G,target=D,kind='normal',enabled=True)
    assert bot.unified_routes(G)[0]['dest_chat']==D
    engine=Mock();monkeypatch.setattr(bot,'chat_engine',lambda cid:engine)
    send(message('hello forward',14,G,U));assert engine.schedule.call_count==1
    with pytest.raises(PermissionError):api(999,'forward',999,source=G,target=D)


def test_transfer_checks_unregistered_live_recipient(local,tmp_path,monkeypatch):
    s,rules,f=prepare(local,tmp_path,reminders=False)
    monkeypatch.setattr(bot,'TG',telegram());monkeypatch.setattr(bot,'BOT_TOKEN','123:test')
    p=mini_app.restore_preview(bot,U,G,'a'*32,f);assert next(x for x in p['archive_chats'] if x['id']==str(OLD))['active_routes']==3
    result=api(U,'restore_direct_selected',G,**p,source_chat=str(OLD),restore_modules=['forwarding'])
    assert rules.registered(UNKNOWN) and rules.get_route(G,UNKNOWN)['finance_enabled']==1
    assert result['migration_report']=={'skipped_routes':1,'disabled_routes':0}
    assert s.transaction_by_key(G,'target-before') and s.transaction_by_key(D,'other-live')
    assert not (s.root/f'chat_{UNKNOWN}').exists()
    assert {r['dest_chat'] for r in bot.unified_routes(G)}=={D,UNKNOWN}


def test_actual_delivery_after_route_restore(local,tmp_path,monkeypatch):
    from forwarding_sql import ForwardEngine
    s,rules,f=prepare(local,tmp_path,reminders=False)
    tg=telegram();monkeypatch.setattr(bot,'TG',tg);monkeypatch.setattr(bot,'BOT_TOKEN','123:test')
    p=mini_app.restore_preview(bot,U,G,'a'*32,f)
    api(U,'restore_direct_selected',G,**p,source_chat=str(OLD),restore_modules=['forwarding'])
    engine=ForwardEngine(rules,s,tg)
    def schedule(msg,txs,day,*,routes):
        for route in routes:assert engine.deliver(msg,route,txs,day)
    monkeypatch.setattr(engine,'schedule',schedule);monkeypatch.setattr(bot,'chat_engine',lambda cid:engine)
    send(message('-20 ARS',71,G,U))
    assert s.transaction_by_key(G,f'tg:{G}:71')
    assert s.transaction_by_key(UNKNOWN,f'fwd:{G}:71:{UNKNOWN}')['amount_minor']==-2000
    assert not s.transaction_by_key(D,f'fwd:{G}:71:{D}')
    assert {c.args[1]['chat_id'] for c in tg.call.call_args_list if c.args[0]=='copyMessage'}=={D,UNKNOWN}
