"""Copy a single verified archive scope into a different physical chat.
Historical Telegram message IDs are not valid in the new chat. No live source
DB is opened; never replay historic deliveries or copy ownership/catalogue.
"""
import hashlib
import json
from contextlib import closing


def source_catalog(out):
    import restore
    titles={}
    for f in sorted(out.glob('chat_*/forwarding.sqlite3')):
        with closing(restore.ro_sqlite(f)) as db:
            for table in ('observed_chats','catalog_chats','known_chats'):
                if not db.execute('SELECT 1 FROM sqlite_master WHERE type=\'table\' AND name=?',(table,)).fetchone():continue
                for cid,title in db.execute('SELECT chat_id,title FROM '+table):
                    if isinstance(title,str) and title.strip():titles[int(cid)]=title[:160]
    return titles


def scoped_id(source,target,kind,key):
    return hashlib.sha256(f'chat-migration-v1:{source}:{target}:{kind}:{key}'.encode()).hexdigest()[:32]


def reminder_file(source_file,dest_file,source,target):
    from reminder_backup import normal_event
    data=json.loads(source_file.read_text(encoding='utf8'))
    if data['chat_id']!=source:raise ValueError('Неверный исходный чат напоминаний.')
    events=[];pairs=set()
    for e in data['events']:
        e=normal_event(e,source);kind=e['entity'];row=json.loads(e['payload'])
        if kind=='deliveries':continue
        key=scoped_id(source,target,kind,e['row_id']);row['id']=key
        if kind=='targets':
            row['reminder_id']=scoped_id(source,target,'reminders',row['reminder_id'])
            if row['chat_id']==source:row['chat_id']=target
            pair=(row['reminder_id'],row['chat_id'])
            if pair in pairs:raise ValueError('После переноса совпали два получателя напоминания. Исправьте архив.')
            pairs.add(pair)
        events.append({**e,'chat_id':target,'row_id':key,'event_id':f"reminders:{target}:{kind}:{key}:{e['revision']}",'payload':json.dumps(row,ensure_ascii=False,separators=(',',':'))})
    dest_file.parent.mkdir(parents=True,exist_ok=True)
    dest_file.write_text(json.dumps({'chat_id':target,'events':events},ensure_ascii=False,separators=(',',':')),encoding='utf8')
    return dest_file


def transform(table,rows,cols,source,target,allowed_routes,report):
    """Return only rows belonging to the chosen source. Detach old message links."""
    if table in ('deliveries','forward_local_overrides','google_manual_cells'):return iter(())
    def generate():
        for values in rows:
            row=dict(zip(cols,values))
            if table=='ledger':
                uid=scoped_id(source,target,'ledger',row['uid'])
                row.update(uid=uid,event_key='migration:'+uid,source_message_id=0,origin_chat_id=None,origin_uid='')
            elif table=='routes':
                dest=int(row['dest_chat'])
                if dest in (source,target):report['skipped_routes']+=1;continue
                if dest not in allowed_routes:
                    row['normal_enabled']=0;row['finance_enabled']=0
                    # Additional mirror switches must not activate an unknown recipient.
                    if 'finance_mirror' in row:row['finance_mirror']=0
                    report['disabled_routes']+=1
            yield tuple(row[c] for c in cols)
    return generate()
