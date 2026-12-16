from contextlib import closing
from unittest.mock import Mock
import json
import pytest
import bot, mini_app, restore
from storage import Storage
from forwarding_sql import ForwardStore
from finance_parser import Transaction
from mini_migration import scoped_id
from test_mini_2782 import local,U,G,D,DAY
from test_mini_2787 import api

OLD=-1003456;UNKNOWN=-1004567;OTHER=-1005678

def prepare(local,tmp_path,token='a'*32,reminders=True):
    s,_,_=local;rules=bot.tenant_rules(U);rules.remember(U,'owner','private')
    for cid,title in [(G,'FO'),(D,'destination')]:
        bot.tenant_directory().claim(cid,U,rules);rules.remember(cid,title,'supergroup')
    s.add_transaction(G,'target-before',DAY,Transaction(-100,'ARS','target before',False),9)
    s.add_transaction(D,'other-live',DAY,Transaction(999,'ARS','other live',False),0)
    rules.set_route(G,U,'normal',True)
    src=Storage(tmp_path/'archive_source');r=ForwardStore(src.root,U)
    r.remember(OLD,'Source company','supergroup');r.remember(OTHER,'Not imported','supergroup')
    src.add_transaction(OLD,f'tg:{OLD}:9',DAY,Transaction(-777,'USD','archive only',False),9)
    src.add_transaction(OLD,f'fwd:{D}:12:{OLD}',DAY,Transaction(250,'ARS','old forwarded',False),10,origin_chat_id=D,origin_uid='old')
    src.add_transaction(OTHER,'other-archive',DAY,Transaction(123,'ARS','never import',False),0)
    src.set_operation_display(OLD,'show_ars',0);s.set_operation_display(G,'show_ars',1)
    r.set_route(OLD,D,'normal',True);r.set_route(OLD,UNKNOWN,'finance',True);r.set_route(OLD,G,'normal',True)
    r.set_setting(OLD,'finance_mode','silent');r.set_setting(OLD,'google_spreadsheet_id','old_google_1234567890')
    with r.connection(OLD) as db:db.execute("INSERT INTO deliveries(source_message,dest_chat,status,delivery_uid) VALUES(9,?,'claimed','archived')",(D,))
    rules.set_setting(G,'google_spreadsheet_id','live_google_1234567890')
    stage=mini_app._restore_root(bot)/f'{U}_{G}_{token}';stage.mkdir();f=stage/'upload.zip'
    def event(table,row):
        key=row['id'];rev=row['revision'];return {'role':'reminders','chat_id':OLD,'entity':table,'row_id':key,'revision':rev,'event_id':f'reminders:{OLD}:{table}:{key}:{rev}','payload':json.dumps(row)}
    key='a'*24;target='b'*24
    events=[event('reminders',dict(id=key,revision=1,text='hello',interval=30,start_date=DAY,end_date='',start_hour=8,end_hour=22,next_at='',enabled=0,completed=0)),event('targets',dict(id=target,revision=1,reminder_id=key,chat_id=OLD,enabled=1))]
    restore.export_business(src.root,f,[OLD,OTHER,U],reminder_rows=[(OLD,events)] if reminders else [],reminder_status='verified_mega' if reminders else 'not_configured')
    return s,rules,f


def test_mapping_exactly_one_destination(local,tmp_path,monkeypatch):
    s,rules,f=prepare(local,tmp_path);p=mini_app.restore_preview(bot,U,G,'a'*32,f)
    assert p['mapping_allowed'] and not p['selected_allowed']
    assert next(x for x in p['archive_chats'] if x['id']==str(OLD))['title']=='Source company'
    calls=[]
    def remote(bot,uid,cid,source,*,apply):
        data=json.loads(source.read_text());assert cid==G and data['chat_id']==G
        assert all(x['chat_id']==G and x['event_id'].startswith(f'reminders:{G}:') for x in data['events'])
        targets=[json.loads(x['payload']) for x in data['events'] if x['entity']=='targets']
        assert targets[0]['chat_id']==G and targets[0]['reminder_id']==scoped_id(OLD,G,'reminders','a'*24)
        assert bool(s.transaction_by_key(G,'target-before'))!=apply
        calls.append(apply);return {'records':1,'targets':1}
    monkeypatch.setattr(mini_app,'restore_reminders_remote',remote)
    r=api(U,'restore_direct_selected',G,**p,source_chat=str(OLD))
    assert r['source_chat']==str(OLD) and r['selected_chat']==str(G) and r['restored_chat_rows']=={str(G):2} and calls==[False,True]
    assert r['backup_saved'] and r['reminder_records']==1
    assert r['migration_report']=={'skipped_routes':1,'disabled_routes':1}
    with closing(s.connect(G)) as db:
        rows=db.execute('SELECT * FROM ledger').fetchall();assert len(rows)==2
        assert {x['amount_minor'] for x in rows}=={-777,250}
        assert all(x['source_message_id']==0 and x['origin_chat_id'] is None and x['event_key'].startswith('migration:') for x in rows)
    assert not s.transaction_by_key(G,'target-before') and s.transaction_by_key(D,'other-live')
    assert not (s.root/f'chat_{OLD}').exists() and not (s.root/f'chat_{OTHER}').exists()
    assert rules.get_route(G,D)['normal_enabled']==1 and rules.get_route(G,U)['normal_enabled']==0
    assert rules.get_route(G,UNKNOWN)['finance_enabled']==0 and rules.get_route(G,G)['normal_enabled']==0
    assert rules.get_setting(G,'finance_mode')=='silent' and rules.get_setting(G,'google_spreadsheet_id')=='live_google_1234567890'
    with rules.connection(G) as db:assert db.execute('SELECT COUNT(*) FROM deliveries').fetchone()[0]==0
    assert s.add_transaction(G,f'tg:{G}:9',DAY,Transaction(100,'ARS','new message',False),9)


def test_invalid_source_no_live_changes(local,tmp_path):
    s,rules,f=prepare(local,tmp_path,reminders=False);p=mini_app.restore_preview(bot,U,G,'a'*32,f)
    with pytest.raises(ValueError,match='нет финансовой базы'):api(U,'restore_direct_selected',G,**p,source_chat=str(D))
    assert s.transaction_by_key(G,'target-before') and s.transaction_by_key(D,'other-live')


def test_reminder_preflight_failure_no_local_changes(local,tmp_path,monkeypatch):
    s,rules,f=prepare(local,tmp_path);p=mini_app.restore_preview(bot,U,G,'a'*32,f)
    monkeypatch.setattr(mini_app,'restore_reminders_remote',Mock(side_effect=ValueError('remote rejected')))
    with pytest.raises(ValueError,match='remote rejected'):api(U,'restore_direct_selected',G,**p,source_chat=str(OLD))
    assert s.transaction_by_key(G,'target-before') and rules.get_route(G,U)['normal_enabled']==1
