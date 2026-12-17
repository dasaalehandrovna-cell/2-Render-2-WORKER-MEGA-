from datetime import datetime
from unittest.mock import Mock
import pytest
import bot, mini_app, reminder_bridge
from storage import Storage
from forwarding_sql import ForwardEngine

U=123456; G=-1001234; D=-1002345
DAY='2026-12-12'

def message(text,mid=1,cid=U,uid=U,**kw):
    return {'chat':{'id':cid,'type':'private' if cid>0 else 'supergroup'},'from':{'id':uid,'first_name':'Test'},'date':int(datetime.fromisoformat(DAY+'T12:00:00-03:00').timestamp()),'message_id':mid,'text':text,**kw}

@pytest.fixture
def local(tmp_path,monkeypatch):
    s=Storage(tmp_path);m=Mock();receipt=Mock();launch=Mock()
    monkeypatch.setattr(bot,'STORE',s);monkeypatch.setattr(bot,'OWNER_ID',U);monkeypatch.setattr(bot,'MEGA',m)
    monkeypatch.setattr(bot,'deferred_call',receipt);monkeypatch.setattr(mini_app,'launch',launch)
    monkeypatch.setattr(bot,'RESTORE_BUSY',set());monkeypatch.setattr(bot,'RESTORE_ACTIVE_JOBS',{})
    monkeypatch.setattr(bot,'ALLOW_GROUP_FINANCE',False)
    return s,receipt,launch

def send(msg):bot._handle_update({'message':msg})

def test_private_first_message_retry_and_same_app_ledger(local):
    s,receipt,launch=local;msg=message('-1500 ARS продукты')
    send(msg);send(msg)
    assert bot.tenant_rules(U).account_started()
    data=mini_app.data(bot,U,{'action':'day','currency':'ARS','day':DAY})
    assert data['count']==1 and data['rows'][0]['amount']=='-150000'
    assert receipt.call_count==1 and not launch.called
    send(message('+100 USD',2));assert s.transaction_by_key(U,f'tg:{U}:2')['amount_minor']==10000
    send(message('/app',3));assert launch.call_count==1

def test_user_forward_and_caption_do_not_dispatch_old_menu(local):
    s,receipt,launch=local
    send(message('+25 EUR',4,forward_origin={'type':'hidden_user'}));send(message('',5,caption='-450 ARS доставка',photo=[{}],forward_date=1))
    send(message('/start',6,forward_origin={'type':'user'}));send(message('📊 Месяц',7))
    assert s.transaction_by_key(U,f'tg:{U}:4')['amount_minor']==2500
    assert s.transaction_by_key(U,f'tg:{U}:5')['amount_minor']==-45000
    assert not launch.called and receipt.call_count==2

def test_finance_mode_and_group_permissions(local,monkeypatch):
    s,receipt,_=local;rules=bot.tenant_rules(U);rules.remember(U,'private','private')
    rules.set_setting(U,'finance_mode','off');send(message('99',1));assert not s.transaction_by_key(U,f'tg:{U}:1')
    bot.tenant_directory().claim(G,U,rules);rules.remember(G,'group','supergroup');rules.set_setting(G,'mini_group:auto_operator','0')
    send(message('50 ARS',2,G,999));assert not s.transaction_by_key(G,f'tg:{G}:2')
    send(message('50 ARS',3,G,U));assert s.transaction_by_key(G,f'tg:{G}:3')['amount_minor']==-5000
    rules.set_setting(G,'mini_group:auto_operator','1');send(message('25 ARS',4,G,999));assert s.transaction_by_key(G,f'tg:{G}:4')['amount_minor']==-2500
    assert not receipt.called

def test_configured_finance_copy_has_source_and_retry_dedup(local,monkeypatch):
    s,receipt,_=local;rules=bot.tenant_rules(U);rules.remember(U,'private','private');rules.remember(D,'dest','supergroup');rules.set_route(U,D,'finance',True)
    tg=Mock();tg.call.return_value={'message_id':88};engine=ForwardEngine(rules,s,tg)
    def schedule(msg,tx,day,*,routes):
        for route in routes:engine.deliver(msg,route,tx,day)
    monkeypatch.setattr(engine,'schedule',schedule);monkeypatch.setattr(bot,'chat_engine',lambda cid:engine)
    msg=message('-20 USD',8,forward_origin={'type':'user'});send(msg);send(msg)
    source=s.transaction_by_key(U,f'tg:{U}:8');copy=s.transaction_by_key(D,f'fwd:{U}:8:{D}')
    assert source and copy and copy['origin_uid']==source['uid'] and copy['amount_minor']==-2000
    assert tg.call.call_count==1

def test_restore_retries_no_loss(local):
    s,_,_=local;bot.RESTORE_BUSY.add(U)
    with pytest.raises(RuntimeError):send(message('50',9))
    bot.RESTORE_BUSY.clear();send(message('50',9));assert s.transaction_by_key(U,f'tg:{U}:9')

def test_ping_interval():assert reminder_bridge.KEEPALIVE_SECONDS==540
