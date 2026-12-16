from unittest.mock import Mock
import pytest
import bot, mini_app
from test_mini_2782 import local,U,G,D,DAY
from test_mini_2787 import api
from test_mini_2798 import prepare,OLD

@pytest.mark.parametrize('modules',[['finance'],['forwarding'],['ui'],['reminders'],['finance','reminders']])
def test_restore_module_selection(local,tmp_path,monkeypatch,modules):
    s,rules,f=prepare(local,tmp_path)
    p=mini_app.restore_preview(bot,U,G,'a'*32,f)
    remote=Mock(return_value={'records':1,'targets':1});monkeypatch.setattr(mini_app,'restore_reminders_remote',remote)
    result=api(U,'restore_direct_selected',G,**p,source_chat=str(OLD),restore_modules=modules)
    assert set(result['restored_modules'])==set(modules)
    assert bool(s.transaction_by_key(G,'target-before'))==('finance' not in modules)
    assert bool(rules.get_route(G,U)['normal_enabled'])==('forwarding' not in modules)
    assert remote.call_count==(2 if 'reminders' in modules else 0)
    with s.connect(G,'ui') as db:
        assert db.execute("SELECT value FROM ui_preferences WHERE scope='panel' AND name='show_ars'").fetchone()[0]==(0 if 'ui' in modules else 1)
    assert s.transaction_by_key(D,'other-live')
    assert not (s.root/f'chat_{OLD}').exists()

def test_edit_after_transfer(local,tmp_path,monkeypatch):
    s,rules,f=prepare(local,tmp_path,reminders=False);p=mini_app.restore_preview(bot,U,G,'a'*32,f)
    api(U,'restore_direct_selected',G,**p,source_chat=str(OLD),restore_modules=['finance'])
    row=api(U,'day',G)['rows'][0]
    api(U,'edit',G,uid=row['uid'],revision=row['revision'],amount='-1200',note='edited')
    actual=s.transaction_by_uid(G,row['uid']);assert actual['amount_minor']==-1200 and actual['note']=='edited'
    api(U,'category_save',G,name='test article',keywords='edited')
    cat=api(U,'articles',G)['categories'][0]
    actual=s.transaction_by_uid(G,row['uid'])
    api(U,'assign',G,uid=actual['uid'],revision=actual['revision'],category=cat['id'])
    assert s.transaction_by_uid(G,row['uid'])['category_id']==cat['id']
    api(U,'category_save',G,category=cat['id'],name='renamed',keywords='new');assert api(U,'articles',G)['categories'][0]['name']=='renamed'
    api(U,'reserve_save',G,amount='1000',note='reserve');rr=api(U,'reserve',G)['entries'][0]
    api(U,'reserve_save',G,id=rr['id'],amount='2000',note='changed');assert api(U,'reserve',G)['entries'][0]['amount_minor']=='2000'
    api(U,'forward_set',U,source=G,target=D,kind='normal',enabled=True);assert rules.get_route(G,D)['normal_enabled']==1
    api(U,'forward_set',U,source=G,target=D,kind='normal',enabled=False);assert rules.get_route(G,D)['normal_enabled']==0
    actual=s.transaction_by_uid(G,row['uid']);entries=[dict(uid=actual['uid'],revision=actual['revision'])]
    ticket=api(U,'delete_preview',G,entries=entries);api(U,'delete',G,entries=entries,**ticket)
    assert not s.transaction_by_uid(G,row['uid'])
    assert s.transaction_by_key(D,'other-live')


def test_already_deleted_reminder_message(local,monkeypatch):
    import reminder_bridge
    tg=Mock();tg.call.side_effect=bot.TelegramError('Bad Request: message to delete not found',400);monkeypatch.setattr(bot,'TG',tg)
    assert reminder_bridge.effect(bot,{'method':'delete_message','params':{'chat_id':U,'message_id':42}}) is True
    tg.call.side_effect=bot.TelegramError('Forbidden',403)
    with pytest.raises(bot.TelegramError):reminder_bridge.effect(bot,{'method':'delete_message','params':{'chat_id':U,'message_id':42}})
