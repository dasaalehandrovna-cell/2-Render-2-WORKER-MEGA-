from unittest.mock import Mock
import pytest
import bot, mini_app
from test_mini_2782 import local, message, send, U,G,D,DAY
from tenant_auth import group_role, set_group_role
from finance_parser import Transaction

ADMIN=234561; ACC=234562; OP=234563; VIEW=234564; OTHER=234565

@pytest.fixture
def shared(local,monkeypatch):
    s,_,_=local;rules=bot.tenant_rules(U)
    rules.remember(U,'owner','private');bot.tenant_directory().claim(G,U,rules);rules.remember(G,'Team','supergroup')
    for uid in (ADMIN,ACC,OP,VIEW,OTHER):bot.tenant_rules(uid).remember(uid,str(uid),'private')
    for uid,role in [(ADMIN,'admin'),(ACC,'accountant'),(OP,'operator'),(VIEW,'viewer')]:set_group_role(rules,G,uid,role)
    tg=Mock();tg.call.return_value={'status':'member','user':{'id':OTHER,'is_bot':False}};monkeypatch.setattr(bot,'TG',tg)
    s.add_transaction(G,'init',DAY,Transaction(-200,'ARS','old',False),0)
    return s,rules,tg

def api(actor,action,chat=G,**p):
    if action in mini_app.FORM_KINDS:
        f=mini_app.form_begin(bot,actor,chat,mini_app.FORM_KINDS[action]);p.update(form_ticket=f['form_ticket'],form_expires=f['expires'])
    return mini_app.data(bot,actor,{'action':action,'chat':chat,'currency':'ARS','day':DAY,**p})

def test_group_discovery_and_isolation(shared):
    for uid,role in [(ADMIN,'admin'),(ACC,'accountant'),(OP,'operator'),(VIEW,'viewer')]:
        chats=api(uid,'chats',uid)['chats'];assert {'id':str(G),'title':'Team','role':role} in chats
        assert api(uid,'day')['role']==role
        with pytest.raises(PermissionError):api(uid,'day',U)
    with pytest.raises(PermissionError):api(OTHER,'day')
    assert api(OTHER,'day',OTHER)['count']==0

def test_finance_permissions(shared):
    for action,kwargs in [('create',{'text':'15','request_id':'a'*32}),('delete_preview',{}),('edit',{}),('assign',{}),('telegram_edit',{}),('finance_mode',{'mode':'off'}),('menu_open',{'screen':'settings'}),('restore_direct',{}),('forward',{}),('reminder_list',{})]:
        with pytest.raises(PermissionError):api(VIEW,action,**kwargs)
    api(OP,'create',text='15',request_id='b'*32);assert api(VIEW,'day')['count']==2
    r=api(OP,'day')['rows'][0]
    for uid in (OP,VIEW):
        with pytest.raises(PermissionError):api(uid,'edit',uid=r['uid'],revision=r['revision'],text='20')
    api(ACC,'edit',uid=r['uid'],revision=r['revision'],text='20')
    assert api(VIEW,'day')['rows'][0]['amount']=='-2000'
    with pytest.raises(PermissionError):api(ACC,'finance_mode',mode='silent')
    api(ADMIN,'finance_mode',mode='silent');assert api(U,'settings')['finance_mode']=='silent'
    assert not mini_app.restore_access(bot,ADMIN,G)

def test_grant_revoke_and_membership(shared):
    _,rules,tg=shared
    with pytest.raises(PermissionError):api(ADMIN,'role_set',user_id=str(OTHER),role='admin',expected='')
    with pytest.raises(PermissionError):api(ADMIN,'role_set',user_id=str(U),role='viewer',expected='')
    tg.call.return_value={'status':'left','user':{'id':OTHER}}
    with pytest.raises(ValueError):api(U,'role_set',user_id=str(OTHER),role='viewer',expected='')
    tg.call.return_value={'status':'member','user':{'id':OTHER,'is_bot':False}}
    api(ADMIN,'role_set',user_id=str(OTHER),role='viewer',expected='');assert api(OTHER,'day')['role']=='viewer'
    with pytest.raises(ValueError):api(U,'role_set',user_id=str(OTHER),role='operator',expected='')
    api(U,'role_set',user_id=str(OTHER),role='operator',expected='viewer')
    api(ADMIN,'role_set',user_id=str(OTHER),role='',expected='operator')
    with pytest.raises(PermissionError):api(OTHER,'day')
    api(U,'role_set',user_id=str(OTHER),role='viewer',expected='blocked')
    bot.handle_account_membership({'chat':{'id':G,'type':'supergroup'},'new_chat_member':{'user':{'id':OTHER},'status':'left'}})
    assert group_role(bot.tenant_directory(),G,OTHER) is None
    with pytest.raises(PermissionError):api(OTHER,'day')

def test_appearance_is_personal_and_order_is_global(shared):
    s,_,_=shared
    for n in range(35):s.add_transaction(G,'test'+str(n),DAY,Transaction(-n,'ARS','x',False),0)
    api(ACC,'mini_view_set',key='order',value='oldest');api(ACC,'mini_view_set',key='layout',value='table')
    p=api(ACC,'day');q=api(ACC,'day',page=1)
    assert [x['number'] for x in p['rows']]==list(range(1,31))
    assert [x['number'] for x in q['rows']]==list(range(31,37))
    assert p['appearance']['layout']=='table'
    assert api(VIEW,'day')['appearance']['layout']=='cards'
    assert api(VIEW,'day')['rows'][0]['number']==36
    with pytest.raises(ValueError):api(ACC,'mini_view_set',key='layout',value='unknown')
    with pytest.raises(PermissionError):api(ACC,'mini_view_set',U,key='layout',value='table')

def test_telegram_roles_and_no_old_panels(shared,monkeypatch):
    s,_,_=shared;monkeypatch.setattr(bot,'ALLOW_GROUP_FINANCE',True)
    send(message('50',20,G,VIEW));assert not s.transaction_by_key(G,f'tg:{G}:20')
    monkeypatch.setattr(bot,'ALLOW_GROUP_FINANCE',False)
    send(message('51',21,G,OP));assert s.transaction_by_key(G,f'tg:{G}:21')['amount_minor']==-5100
    bot._handle_update({'edited_message':message('60',21,G,OP)});assert s.transaction_by_key(G,f'tg:{G}:21')['amount_minor']==-6000
    with pytest.raises(ValueError):api(U,'display_setting',key='operation_style',value=2)
    assert bot.render(G) is None
    assert not any(x['key'] in ('ack','render') for x in api(U,'settings')['timers'])

def test_group_role_grant_cas(shared):
    _,rules,_=shared
    with pytest.raises(ValueError):set_group_role(rules,G,VIEW,'operator',expected='')
    set_group_role(rules,G,ADMIN,'')
    with pytest.raises(PermissionError):set_group_role(rules,G,VIEW,'operator',expected='viewer',actor=ADMIN)

def test_native_business_settings(shared):
    s,_,_=shared
    api(ADMIN,'currency_add',new_currency='EUR')
    assert 'EUR' in api(ACC,'day')['currencies']
    with pytest.raises(PermissionError):api(ACC,'currency_add',new_currency='BRL')
    api(ADMIN,'currency_remove',currency='EUR');assert 'EUR' not in api(ACC,'day')['currencies']
    api(ACC,'category_save',name='Food',keywords='old');r=api(ACC,'articles')['categories'][0]
    with pytest.raises(PermissionError):api(OP,'category_delete',category=r['id'])
    api(ACC,'category_delete',category=r['id']);assert not api(ACC,'articles')['categories'];assert api(ACC,'day')['count']==1
