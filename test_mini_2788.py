import pytest
import bot, mini_app, mini_group
from test_mini_2787 import shared, api, U, G, ADMIN, OP, VIEW, OTHER
from test_mini_2782 import local, send, message, DAY
from test_mini_app_2771 import sign
from tenant_auth import set_group_role

TOKEN='test-not-a-real-token'

@pytest.fixture
def group(shared,monkeypatch):
    s,rules,tg=shared
    monkeypatch.setattr(bot,'BOT_TOKEN',TOKEN)
    monkeypatch.setattr(bot,'_bot_username',lambda:'test_group_bot')
    calls=[]
    def remote(method,p=None,timeout=8):
        p=p or {};calls.append((method,p))
        if method=='getChatMember':return {'status':'member','user':{'id':p['user_id'],'is_bot':False}}
        if method=='sendMessage':return {'message_id':900+sum(m=='sendMessage' for m,_ in calls)}
        return True
    tg.call.side_effect=remote
    return s,rules,tg,calls


def test_link_and_authenticated_context(group):
    link=mini_group.token(TOKEN,G,True)
    assert mini_group.decode(TOKEN,link)==(G,True)
    with pytest.raises(ValueError):mini_group.decode('other',link)
    raw=sign(uid=OP,token=TOKEN,start_param=link)
    assert mini_app.authenticate(raw,TOKEN,with_start=True)==(OP,link)
    with pytest.raises(PermissionError):mini_app.authenticate(raw.replace(link,mini_group.token(TOKEN,G)),TOKEN,with_start=True)
    assert mini_app.data(bot,OP,{'action':'chats'},link)['launch']=={'chat':str(G),'add':True}
    assert mini_app.data(bot,VIEW,{'action':'chats'},link)['launch']=={'chat':str(G),'add':False}
    assert mini_app.data(bot,OTHER,{'action':'chats'},link)['launch']=={'chat':str(G),'add':True}
    assert mini_app.data(bot,OP,{'action':'chats','start_param':link})['launch'] is None
    set_group_role(group[1],G,OP,'blocked')
    with pytest.raises(PermissionError):mini_app.data(bot,OP,{'action':'chats'},link)


def test_membership_required(group):
    group[2].call.side_effect=lambda method,p=None,timeout=8:{'status':'left','user':{'id':VIEW}}
    with pytest.raises(PermissionError):mini_app.data(bot,VIEW,{'action':'chats'},mini_group.token(TOKEN,G))


def test_durable_button_and_recreation(group):
    s,rules,tg,calls=group
    assert mini_group.publish(bot,G)
    mid=rules.get_setting(G,'mini_group:message_id')
    assert mid=='901'
    assert mini_group.publish(bot,G)
    assert len([1 for m,_ in calls if m=='sendMessage'])==1
    assert len([1 for m,_ in calls if m=='pinChatMessage'])==1
    sent=next(p for m,p in calls if m=='sendMessage')
    assert sent['reply_markup']['inline_keyboard'][0][0]['url'].startswith('https://t.me/test_group_bot?startapp=g_')
    remote=tg.call.side_effect
    def missing(method,p=None,timeout=8):
        if method=='editMessageText':raise bot.TelegramError('Bad Request: message to edit not found',400)
        return remote(method,p,timeout)
    tg.call.side_effect=missing
    assert mini_group.publish(bot,G,manual=True)
    assert rules.get_setting(G,'mini_group:message_id')=='902'
    def timeout(method,p=None,timeout=8):
        if method=='editMessageText':raise bot.TelegramError('TELEGRAM_NETWORK_OR_TIMEOUT')
        return remote(method,p,timeout)
    tg.call.side_effect=timeout
    assert not mini_group.publish(bot,G)
    assert len([1 for m,_ in calls if m=='sendMessage'])==2


def test_settings_and_group_commands(group):
    s,rules,tg,calls=group
    assert api(ADMIN,'group_entry_get')['integration']==mini_group.DEFAULTS
    with pytest.raises(PermissionError):api(VIEW,'group_entry_set',key='public_balance',value=True)
    with pytest.raises(PermissionError):api(U,'group_entry_get',U)
    api(ADMIN,'group_entry_set',key='publish',value=False)
    assert not mini_group.publish(bot,G)
    send(message('/app',10,G,VIEW))
    assert rules.get_setting(G,'mini_group:message_id')=='901'
    api(ADMIN,'group_entry_set',key='pin',value=False)
    assert any(m=='unpinChatMessage' for m,_ in calls)
    api(ADMIN,'group_entry_set',key='telegram_input',value=False)
    send(message('100',11,G,OP))
    assert not s.transaction_by_key(G,f'tg:{G}:11')
    api(ADMIN,'group_entry_set',key='telegram_input',value=True)
    send(message('100',12,G,OP))
    assert s.transaction_by_key(G,f'tg:{G}:12')
    assert not mini_group.balance(bot,G,VIEW)
    api(ADMIN,'group_entry_set',key='public_balance',value=True)
    assert mini_group.balance(bot,G,VIEW)
    assert not mini_group.balance(bot,G,OTHER)
    api(ADMIN,'group_entry_set',key='quick_add',value=False)
    assert mini_app.data(bot,OP,{'action':'chats'},mini_group.token(TOKEN,G,True))['launch']['add'] is False
