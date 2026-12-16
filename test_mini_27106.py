from unittest.mock import Mock
import pytest
import bot, mini_app, reminder_bridge
from tenant_auth import group_members, group_role
from test_mini_2782 import local,U,G,D,DAY,message,send
from test_mini_2787 import api


def test_system_owner_manages_confirmed_groups_without_claiming(local,monkeypatch):
    s,_,_=local;r=bot.system_routes();r.remember(U,'owner','private')
    other=U+99;own=bot.tenant_rules(other);own.remember(other,'Other','private')
    bot.tenant_directory().claim(G,other,own);own.remember(G,'Tenant group','supergroup')
    r.catalog_seen(G,'Tenant group','supergroup');r.catalog_seen(D,'Unbound group','supergroup')
    channel=-1007777;r.catalog_seen(channel,'Channel','channel')
    chats={x['id'] for x in api(U,'chats',U)['chats']};assert {str(G),str(D)}<=chats and str(channel) not in chats
    assert {str(G),str(D),str(channel)}<={x['id'] for x in api(U,'forward',U)['chats']}
    assert {G,D}<={x['id'] for x in reminder_bridge.target_scope(bot,U,U)}
    api(U,'finance_mode',G,mode='silent');assert api(U,'settings',G)['finance_mode']=='silent'
    api(U,'group_entry_set',D,key='telegram_input',value=False);assert not api(U,'group_entry_get',D)['integration']['telegram_input']
    assert mini_app.restore_access(bot,U,G) and mini_app.restore_access(bot,U,D)
    assert bot.chat_owner(G)==other and bot.chat_owner(D) is None
    with pytest.raises(PermissionError):api(U,'day',other)
    with pytest.raises(PermissionError):api(other,'day',D)
    r.catalog_seen(D,'Unbound group','supergroup',status='left');r.suspend(D)
    assert str(D) not in {x['id'] for x in api(U,'chats',U)['chats']}
    assert D not in {x['id'] for x in reminder_bridge.target_scope(bot,U,U)}


def test_group_member_picker_and_grant(local,monkeypatch):
    _,_,_=local;r=bot.system_routes();r.remember(U,'owner','private');r.catalog_seen(G,'FO','supergroup')
    person=U+12;admin=U+13;unknown=U+14
    monkeypatch.setattr(bot,'_background_group_claim',Mock())
    bot.tenant_rules(person).remember(person,'person','private')
    send(message('hello',12,G,person,**{'from':{'id':person,'first_name':'Anna','username':'anna'}}))
    def call(method,params=None,timeout=None):
        if method=='getChatAdministrators':return [{'user':{'id':admin,'first_name':'Boris'}},{'user':{'id':U,'first_name':'Owner'}}]
        if method=='getChatMember':return {'status':'member' if params['user_id']==person else 'left','user':{'id':params['user_id'],'first_name':'Anna','username':'anna'}}
        return True
    tg=Mock();tg.call.side_effect=call;monkeypatch.setattr(bot,'TG',tg)
    data=api(U,'role_list',G);assert data['admins_refreshed'];assert {x['id']:x['title'] for x in data['candidates']}=={str(person):'Anna · @anna',str(admin):'Boris'}
    api(U,'role_set',G,user_id=str(person),role='operator',expected='');assert group_role(bot.tenant_directory(),G,person)=='operator'
    assert api(U,'role_list',G)['members'][0]['title']=='Anna · @anna'
    assert api(person,'day',G)['role']=='operator'
    with pytest.raises(ValueError):api(U,'role_set',G,user_id=str(unknown),role='viewer',expected='')
    with pytest.raises(PermissionError):api(person,'role_list',G)
    bot.handle_account_membership({'chat':{'id':G,'type':'supergroup'},'new_chat_member':{'user':{'id':person},'status':'left'}})
    assert person not in group_members(bot.tenant_directory(),G)
    assert group_role(bot.tenant_directory(),G,person) is None
    with pytest.raises(PermissionError):api(person,'day',G)


def test_owner_explicit_discovery(local,monkeypatch):
    _,_,_=local;r=bot.system_routes();r.remember(U,'owner','private')
    def call(method,params=None,timeout=None):
        if method=='getMe':return {'id':123}
        if method=='getChatMember':return {'status':'member' if params['chat_id']==G else 'left'}
        if method=='getChat':return {'id':G,'type':'supergroup','title':'New group'}
    tg=Mock();tg.call.side_effect=call;monkeypatch.setattr(bot,'TG',tg)
    api(U,'group_attach',U,group_id=str(G));assert mini_app.allowed(bot,U,G)
    with pytest.raises(ValueError):api(U,'group_attach',U,group_id=str(D))
