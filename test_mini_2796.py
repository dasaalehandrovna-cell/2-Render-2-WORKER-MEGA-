from unittest.mock import Mock
import bot, mini_app
from finance_parser import Transaction
from test_mini_2782 import local,U,G,D,DAY
from test_mini_2787 import api


def test_archive_absent_is_hidden_preserved_and_routes_stop(local,monkeypatch):
    s,_,_=local;rules=bot.tenant_rules(U);rules.remember(U,'owner','private')
    unknown=-1009998
    for cid,title in [(G,'FO'),(D,'absent'),(unknown,'network')]:
        bot.tenant_directory().claim(cid,U,rules);rules.remember(cid,title,'supergroup');rules.catalog_seen(cid,title,'supergroup')
        s.add_transaction(cid,'old',DAY,Transaction(20,'ARS','old',False),0)
    rules.set_route(G,D,'normal',True);rules.set_route(D,G,'finance',True);rules.set_route(G,unknown,'normal',True)
    tg=Mock()
    def call(method,params=None,timeout=None):
        if method=='getMe':return {'id':123,'is_bot':True}
        if method=='getChat':return {'id':params['chat_id']}
        if params['chat_id']==D:return {'status':'left'}
        if params['chat_id']==unknown:raise bot.TelegramError('timeout')
        return {'status':'administrator'}
    tg.call.side_effect=call;monkeypatch.setattr(bot,'TG',tg)
    result=api(U,'chat_reconcile',U)
    assert result=={'archived':1,'unknown':1}
    assert api(U,'chat_archive',U)['rows']==[{'id':str(D),'title':'absent'}]
    assert str(D) not in {x['id'] for x in api(U,'chats',U)['chats']}
    assert not mini_app.allowed(bot,U,D)
    assert not rules.routes_fast(D)
    assert [x['dest_chat'] for x in rules.routes_fast(G)]==[unknown]
    assert rules.get_route(G,D)['normal_enabled']==1 and rules.get_route(D,G)['finance_enabled']==1
    assert s.transaction_by_key(D,'old') and mini_app.allowed(bot,U,unknown)
    # Only the existing verified membership path may re-enable routing.
    monkeypatch.setattr(bot.mini_group,'publish',Mock())
    bot.handle_bot_membership({'chat':{'id':D,'title':'absent','type':'supergroup'},'from':{'id':U},'new_chat_member':{'status':'administrator'}})
    assert mini_app.allowed(bot,U,D) and rules.routes_fast(D)
    assert api(U,'chat_archive',U)['rows']==[]


def test_inactive_chat_cannot_receive_dispatcher_reminder(local):
    import reminder_bridge,pytest
    _,_,_=local;rules=bot.tenant_rules(U);rules.remember(U,'owner','private');rules.suspend(D)
    with pytest.raises(ValueError,match='Archived chat'):
        reminder_bridge.effect(bot,{'method':'send_message','params':{'chat_id':D,'text':'test'}})
