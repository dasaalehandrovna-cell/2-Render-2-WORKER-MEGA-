import gzip, shutil, sqlite3
from contextlib import closing
from unittest.mock import Mock
import pytest
import bot, mini_app, restore
from storage import Storage
from finance_parser import Transaction
from test_mini_2782 import local, message, send, U, G, D, DAY
from test_mini_2783 import api


def test_bare_number_first_message_and_legacy_env(local):
    s, receipt, _=local
    assert bot.FINANCE_LEGACY_INPUT is True
    send(message('1500',101));send(message('0',102));send(message('12,50',103));send(message('+25',104))
    for mid,amount in [(101,-150000),(102,0),(103,-1250),(104,2500)]:
        assert s.transaction_by_key(U,f'tg:{U}:{mid}')['amount_minor']==amount
    assert receipt.call_count==4
    p=api('parse_text',text='1500');assert p['amount']=='-150000'
    api('create',text='1500',request_id='b'*32);assert s.transaction_by_key(U,f'web:{U}:'+('b'*32))['amount_minor']==-150000


def test_selected_currency_and_numeric_no_debounce(local):
    s,_,_=local;send(message('1',105));s.ensure_currency(U,'USD')
    mini_app.data(bot,U,{'action':'telegram_currency','currency':'USD'})
    s.update_panel(U,view_screen='calendar')
    for mid in (106,107):
        msg=message('12',mid)
        assert not bot._drop_rapid_webhook_button({'message':msg})
        send(msg)
        r=s.transaction_by_key(U,f'tg:{U}:{mid}');assert (r['amount_minor'],r['currency'])==(-1200,'USD')


def test_bot_forward_switch_per_source(local,monkeypatch):
    s,_,_=local;rules=bot.tenant_rules(U);rules.remember(U,'private','private');rules.remember(G,'source','supergroup');rules.remember(D,'target','supergroup');rules.set_route(G,D,'normal',True);rules.set_route(U,D,'normal',True)
    engine=Mock();monkeypatch.setattr(bot,'chat_engine',lambda cid:engine)
    post=message('Автоматический чек 150',108,G,555,**{'from':{'id':555,'is_bot':True}})
    send(post);assert not engine.schedule.called
    api('forward_set',source=str(G),target=str(D),kind='bots',enabled=True)
    assert api('forward',source=str(G),target=str(D))['bot_messages'] is True
    send(post);assert engine.schedule.call_count==1
    assert not s._file(G).is_file() or not s.transaction_by_key(G,f'tg:{G}:108')
    # Manual forward from a bot still counts in the user's own ledger.
    send(message('100',109,forward_origin={'type':'user','sender_user':{'id':555,'is_bot':True}}))
    assert s.transaction_by_key(U,f'tg:{U}:109')['amount_minor']==-10000
    assert engine.schedule.call_count==1
    api('forward_set',source=str(U),target=str(D),kind='bots',enabled=True)
    send(message('200',110,forward_origin={'type':'user','sender_user':{'id':555,'is_bot':True}}));assert engine.schedule.call_count==2
    monkeypatch.setattr(bot,'BOT_TOKEN','555:dummy');send(post);assert engine.schedule.call_count==2
    api('forward_set',source=str(G),target=str(D),kind='bots',enabled=False)
    assert rules.get_setting(G,'forward_bot_messages')=='0'


def test_manual_gzip_restore_and_idempotence(local,tmp_path):
    s,_,_=local;send(message('100',111));source=Storage(tmp_path/'ordinary');source.add_transaction(U,'ordinary-key',DAY,Transaction(-35000,'ARS','old',False),0)
    def preview(token):
        stage=mini_app._restore_root(bot)/f'{U}_{U}_{token}';stage.mkdir();dest=stage/'upload.zip'
        with source._file(U).open('rb') as src,gzip.open(dest,'wb') as out:shutil.copyfileobj(src,out)
        return mini_app.legacy_restore_preview(bot,U,U,token,dest,'backup.sqlite3.gz')
    p=preview('a'*32);assert p['records']==1 and p['legacy'] and p['all_allowed'];assert not s.transaction_by_key(U,'ordinary-key')
    with pytest.raises(ValueError):api('legacy_restore_apply',**{**p,'digest':'0'*64},scope='current')
    api('legacy_restore_apply',**p,scope='current');assert s.transaction_by_key(U,'ordinary-key')['amount_minor']==-35000
    assert s.transaction_by_key(U,f'tg:{U}:111')['amount_minor']==-10000
    p=preview('c'*32);r=api('legacy_restore_apply',**p,scope='current');assert 'пропущено дублей: 1' in r['notice'];assert s.verify_finance(U)['ok']
    with pytest.raises(ValueError):api('legacy_restore_apply',**p,scope='current')


def test_legacy_csv_restore_cancel(local):
    s,_,_=local;send(message('1',112));token='d'*32;stage=mini_app._restore_root(bot)/f'{U}_{U}_{token}';stage.mkdir();dest=stage/'upload.zip'
    with gzip.open(dest,'wt') as out:out.write('uid,event_key,day_key,currency,amount_minor,note\n12345678901234567890123456789012,old,2026-12-12,USD,-5000,old\n')
    p=mini_app.legacy_restore_preview(bot,U,U,token,dest,'export.csv.gz');assert p['records']==1
    api('legacy_restore_cancel',**p);assert not stage.exists();assert not s.transaction_by_key(U,'old')


def test_telegram_manual_restore_commands(local,monkeypatch):
    s,_,_=local;action=Mock();monkeypatch.setattr(bot,'restore_menu_action',action)
    doc={'file_name':'normal.sqlite3.gz','file_id':'file','file_size':100}
    send(message('backup 123',113,document=doc,forward_origin={'type':'channel'}));action.assert_called_with(U,U,'/restore',{'document':doc},'private')
    assert not s.transaction_by_key(U,f'tg:{U}:113') and s.is_control_input(U,113)
    send(message('/restore_confirm',114));assert action.call_args.args[2]=='✅ Подтвердить восстановление'
    send(message('/restore_cancel',115));assert action.call_args.args[2]=='❌ Отмена восстановления'


def test_manual_telegram_real_preview_and_apply(local,tmp_path,monkeypatch):
    s,receipt,_=local;send(message('100',116));source=Storage(tmp_path/'other');source.add_transaction(U,'tgbackup',DAY,Transaction(700,'USD','original',False),0)
    archive=tmp_path/'ordinary.sqlite3.gz'
    with source._file(U).open('rb') as src,gzip.open(archive,'wb') as out:shutil.copyfileobj(src,out)
    tg=Mock();tg.call.return_value={'file_path':'backup.gz','file_size':archive.stat().st_size};tg.download_file.side_effect=lambda remote,path:shutil.copyfile(archive,path)
    monkeypatch.setattr(bot,'TG',tg);monkeypatch.setattr(bot,'DATA_DIR',str(tmp_path/'live'));monkeypatch.setattr(bot,'RESTORE_PENDING',{});monkeypatch.setattr(bot,'RESTORE_STATUS',{});monkeypatch.setattr(bot,'render',Mock());monkeypatch.setattr(bot,'open_dashboard',Mock())
    bot.RESTORE_BUSY.add(U);bot._stage_restore(U,U,'private','ordinary.sqlite3.gz','fakefile')
    assert bot.RESTORE_PENDING[U]['preview']['records']==1 and not s.transaction_by_key(U,'tgbackup')
    job=bot.RESTORE_PENDING.pop(U);bot.RESTORE_BUSY.add(U);bot.RESTORE_ACTIVE_JOBS[U]=job;bot._apply_restore(U,job)
    assert s.transaction_by_key(U,'tgbackup')['amount_minor']==700 and s.transaction_by_key(U,f'tg:{U}:116')['amount_minor']==-10000
    assert not bot.RESTORE_BUSY and not bot.RESTORE_ACTIVE_JOBS
