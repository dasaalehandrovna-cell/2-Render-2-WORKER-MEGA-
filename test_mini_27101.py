import json
from mini_migration import reminder_file, normalize_reminder_targets, scoped_id


def event(chat,kind,row):
    key=row['id'];rev=row['revision']
    return dict(role='reminders',entity=kind,chat_id=chat,row_id=key,revision=rev,event_id=f'reminders:{chat}:{kind}:{key}:{rev}',payload=json.dumps(row))


def test_remapped_duplicate_and_disabled_recipients(tmp_path):
    source=123456;target=-1001234;unknown=-1009876
    key='a'*24;other='b'*24;direct='c'*24
    def reminder(k,route='auto'):
        return event(source,'reminders',dict(id=k,revision=1,enabled=1,next_at='2026-12-16T12:00:00',delivery_route=route))
    def recipient(k,who,en,ch,rev=1):
        return event(source,'targets',dict(id=ch*24,reminder_id=k,chat_id=who,enabled=en,revision=rev))
    original=[reminder(key),reminder(other),reminder(direct,'direct'),recipient(key,source,1,'d'),recipient(key,target,0,'e',2),recipient(other,unknown,1,'f'),recipient(direct,unknown,1,'1')]
    a=tmp_path/'a.json';b=tmp_path/'b.json';a.write_text(json.dumps(dict(chat_id=source,events=original)))
    reminder_file(a,b,source,target);data=json.loads(b.read_text())
    assert data['merged_recipients']==1
    events,report=normalize_reminder_targets(data,{target})
    assert report==dict(merged_recipients=1,disabled_recipients=1,paused_reminders=1)
    rows=[(e['entity'],json.loads(e['payload'])) for e in events]
    targets=[r for t,r in rows if t=='targets'];reminders={r['id']:r for t,r in rows if t=='reminders'}
    assert len(targets)==3
    match=next(r for r in targets if r['reminder_id']==scoped_id(source,target,'reminders',key))
    assert match['chat_id']==target and match['enabled']==1 and match['revision']==2
    assert reminders[scoped_id(source,target,'reminders',other)]['enabled']==0
    assert reminders[scoped_id(source,target,'reminders',direct)]['enabled']==1
    assert next(r for r in targets if r['reminder_id']==scoped_id(source,target,'reminders',direct))['enabled']==1
    # Canonical recipient identity and merged state do not depend on archive order.
    a.write_text(json.dumps(dict(chat_id=source,events=list(reversed(original)))))
    reminder_file(a,b,source,target)
    assert sorted(json.loads(b.read_text())['events'],key=lambda e:e['event_id'])==sorted(data['events'],key=lambda e:e['event_id'])
