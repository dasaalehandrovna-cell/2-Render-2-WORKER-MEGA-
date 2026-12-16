from unittest.mock import Mock
import pytest
import bot,mini_app
from tenant_auth import group_members,group_role
from test_mini_2782 import local,U,G,D,message,send
from test_mini_2787 import api


def setup(local,monkeypatch):
    r=bot.system_routes();r.remember(U,'Owner','private');r.catalog_seen(G,'FO','supergroup');r.catalog_seen(D,'Other','supergroup')
    person=U+100
    def call(method,params=None,timeout=None):
        if method=='sendMessage':return {'message_id':30}
        if method=='getChatAdministrators':return [{'user':{'id':U,'first_name':'Owner'}}]
        if method=='getChatMemberCount':return 8
        if method=='getChatMember':return {'status':'member' if params['chat_id']==G else 'left','user':{'id':params['user_id'],'first_name':'Anna'}}
        return True
    tg=Mock();tg.call.side_effect=call;monkeypatch.setattr(bot,'TG',tg);monkeypatch.setattr(bot,'_bot_username',lambda:'test_bot')
    return r,person,tg


def shared_event(request_id,person,actor=U):
    return message('',25,actor,actor,users_shared={'request_id':request_id,'users':[{'user_id':person}]})


def test_native_pick_and_grant(local,monkeypatch):
    r,person,tg=setup(local,monkeypatch)
    result=api(U,'role_pick_begin',G);assert result['bot_url']=='https://t.me/test_bot'
    request=tg.call.call_args.args[1]['reply_markup']['keyboard'][0][0]['request_users'];assert request['user_is_bot'] is False
    rid=request['request_id']
    assert api(U,'role_list',G)['selection']['state']=='waiting'
    send(shared_event(rid,person,actor=U+1));assert api(U,'role_list',G)['selection']['state']=='waiting'
    send(shared_event(rid,person));assert api(U,'role_list',D)['selection']['state']=='idle'
    data=api(U,'role_list',G);assert data['total_count']==8 and data['known_count']==2
    assert data['selection']['id']==str(person) and {'id':str(person),'title':'Anna'} in data['candidates']
    assert group_role(bot.tenant_directory(),G,person) is None
    api(U,'role_set',G,user_id=str(person),role='viewer',expected='');assert group_role(bot.tenant_directory(),G,person)=='viewer'
    assert api(U,'role_list',G)['granted_count']==1
    assert not local[0].transaction_by_key(U,f'tg:{U}:25')


def test_wrong_group_expired_and_replay(local,monkeypatch):
    _,person,tg=setup(local,monkeypatch)
    api(U,'role_pick_begin',D);pending=mini_app._MEMBER_PICK.get(mini_app.member_pick_key(bot,U));rid=pending['request_id']
    send(shared_event(rid,person));assert api(U,'role_list',D)['selection']['state']=='rejected';assert person not in group_members(bot.tenant_directory(),D)
    send(shared_event(rid,person));assert api(U,'role_list',D)['selection']['state']=='idle'
    api(U,'role_pick_begin',G);pending=mini_app._MEMBER_PICK.get(mini_app.member_pick_key(bot,U));pending['expires']=0
    send(shared_event(pending['request_id'],person));assert api(U,'role_list',G)['selection']['state']=='expired'
    with pytest.raises(PermissionError):api(person,'role_pick_begin',G)
