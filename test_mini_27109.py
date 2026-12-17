from unittest.mock import Mock
import pytest
import bot, mini_app, mini_group
from finance_parser import Transaction
from test_mini_2782 import local,U,G,D,DAY,message,send
from test_mini_2787 import api
from tenant_auth import group_role,set_group_role

def test_default_operator_and_explicit_override(local,monkeypatch):
    s,_,_=local;r=bot.system_routes();r.remember(U,'Owner','private');r.catalog_seen(G,'FO','supergroup');r.catalog_seen(D,'Other','supergroup')
    person=U+101;outsider=U+102
    monkeypatch.setattr(bot,'_background_group_claim',Mock())
    tg=Mock();tg.call.return_value={'status':'member','user':{'id':person,'first_name':'Anna'}};monkeypatch.setattr(bot,'TG',tg)
    send(message('-20 ARS',1,G,person));assert s.transaction_by_key(G,f'tg:{G}:1')['amount_minor']==-2000
    assert api(person,'day',G)['role']=='operator'
    assert str(G) in {x['id'] for x in api(person,'chats',person)['chats']}
    with pytest.raises(PermissionError):api(outsider,'day',G)
    with pytest.raises(PermissionError):api(person,'day',D)
    with pytest.raises(PermissionError):api(person,'finance_mode',G,mode='off')
    api(U,'role_set',G,user_id=str(person),role='viewer',expected='')
    send(message('-20 ARS',2,G,person));assert not s.transaction_by_key(G,f'tg:{G}:2')
    api(U,'role_set',G,user_id=str(person),role='',expected='viewer')
    send(message('-20 ARS',3,G,person));assert not s.transaction_by_key(G,f'tg:{G}:3')
    with pytest.raises(PermissionError):api(person,'day',G)
    api(U,'role_set',G,user_id=str(person),role='operator',expected='blocked')
    send(message('-20 ARS',4,G,person));assert s.transaction_by_key(G,f'tg:{G}:4')
    bot.handle_account_membership({'chat':{'id':G,'type':'supergroup'},'new_chat_member':{'user':{'id':person},'status':'left'}})
    with pytest.raises(PermissionError):api(person,'day',G)
    assert group_role(bot.tenant_directory(),G,person) is None
    api(U,'group_entry_set',G,key='auto_operator',value=False)
    send(message('-20 ARS',5,G,person));assert not s.transaction_by_key(G,f'tg:{G}:5')
    api(U,'group_entry_set',G,key='auto_operator',value=True)
    api(U,'finance_mode',G,mode='off');send(message('-20 ARS',6,G,person));assert not s.transaction_by_key(G,f'tg:{G}:6')
    api(U,'finance_mode',G,mode='silent');api(U,'group_entry_set',G,key='telegram_input',value=False);send(message('-20 ARS',7,G,person));assert not s.transaction_by_key(G,f'tg:{G}:7')

def test_calendar_signs_by_currency(local):
    s,_,_=local;bot.system_routes().remember(U,'Owner','private')
    for i,(day,currency,amount) in enumerate([('2026-12-01','ARS',-100),('2026-12-02','ARS',100),('2026-12-03','ARS',100),('2026-12-03','ARS',-100),('2026-12-01','USD',100),('2026-12-04','USD',-100),('2026-11-30','ARS',-100)]):
        s.add_transaction(U,str(i),day,Transaction(amount,currency,'x',False),0)
    data=api(U,'calendar_days',U,month='2026-12');assert data['activity']=={'2026-12-01':'expense','2026-12-02':'income','2026-12-03':'both'}
    data=api(U,'calendar_days',U,month='2026-12',currency='USD');assert data['activity']=={'2026-12-01':'income','2026-12-04':'expense'}

def test_full_launch_text_keyboard_and_legacy_bridge(local,monkeypatch):
    # The common fixture mocks launch; call the real implementation without changing module state.
    import types
    real=types.ModuleType('mini_app_real');real.__file__=mini_app.__file__;exec(compile(open(mini_app.__file__).read(),mini_app.__file__,'exec'),real.__dict__)
    monkeypatch.setattr(bot,'PUBLIC_URL','https://example.com');calls=Mock(return_value={'message_id':1});monkeypatch.setattr(bot,'safe_call',calls)
    real.launch(bot,U,U);first,last=[x.args[1] for x in calls.call_args_list]
    assert first['reply_markup']['keyboard'][0][0]=={'text':mini_app.OPEN_LABEL}
    assert last['reply_markup']['inline_keyboard'][0][0]['web_app']['url']=='https://example.com/mini'
    calls.reset_mock();send(message(mini_app.OPEN_LABEL,1));assert calls.call_args.args[1]['reply_markup']['inline_keyboard'][0][0]['web_app']['url']=='https://example.com/mini'
    send(message('',2,web_app_data={'data':'mini_open'}));assert local[2].call_count==1
    send(message('',3,G,U,web_app_data={'data':'mini_open'}));assert local[2].call_count==1
    assert not local[0].transaction_by_key(U,f'tg:{U}:2')
