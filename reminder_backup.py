"""Authenticated row-journal bridge to the main bot's existing MEGA transport.
Immutable content-addressed batches; no finance SQL, no shared business lock.
"""
import hashlib
import json
import logging
import re
import tempfile
import shutil
import time
from pathlib import Path
from mega_restore_v275 import _run, _lsf

CHAT=re.compile(r'-?[1-9][0-9]{0,18}')
ROW=re.compile(r'[0-9a-f]{24,64}')
FILE=re.compile(r'([0-9a-f]{64})(?: \([1-9][0-9]{0,5}\))?\.json')
SNAP=re.compile(r's([0-9]{20})-([0-9a-f]{64})\.json')
SNAP_BYTES=16*1024*1024
TABLES={'reminders','targets','deliveries'}
MAX_BATCH=25
MAX_BYTES=512*1024
LOG=logging.getLogger(__name__)

# Only these static codes may be returned to the authenticated caller.
REASONS={
    'chat':'INVALID_CHAT','scope':'INVALID_SCOPE','row':'INVALID_ROW',
    'event id':'INVALID_EVENT_ID','payload':'INVALID_PAYLOAD',
    'invalid chat directory':'INVALID_CHAT_DIRECTORY','batch':'INVALID_BATCH',
    'duplicate':'DUPLICATE_EVENT','batch size':'BATCH_TOO_LARGE',
    'journal listing':'INVALID_JOURNAL_LISTING',
    'duplicate journal object':'DUPLICATE_OBJECT_SIZE_CONFLICT',
    'journal history too large':'JOURNAL_HISTORY_TOO_LARGE',
    'journal missing or truncated':'JOURNAL_MISSING_OR_TRUNCATED',
    'journal checksum':'JOURNAL_CHECKSUM_INVALID','journal batch':'INVALID_JOURNAL_BATCH',
    'conflicting revision':'CONFLICTING_LATEST_REVISION',
    'restore too large':'RESTORE_TOO_LARGE','action':'INVALID_ACTION',
}

def error_code(exc):
    if isinstance(exc,json.JSONDecodeError):return 'INVALID_JSON'
    return REASONS.get(str(exc),'INVALID_REQUEST') if isinstance(exc,ValueError) else 'INVALID_REQUEST'


def chat_id(value):
    if type(value) is not int or not CHAT.fullmatch(str(value)):raise ValueError('chat')
    return value


def normal_event(e,cid):
    if not isinstance(e,dict) or e.get('role')!='reminders' or e.get('chat_id')!=cid:raise ValueError('scope')
    table=e.get('entity');key=e.get('row_id');rev=e.get('revision')
    if table not in TABLES or not isinstance(key,str) or not ROW.fullmatch(key) or type(rev) is not int or not 1<=rev<2**63:raise ValueError('row')
    if e.get('event_id')!=f'reminders:{cid}:{table}:{key}:{rev}':raise ValueError('event id')
    row=json.loads(e['payload'])
    if not isinstance(row,dict) or row.get('id')!=key or row.get('revision')!=rev:raise ValueError('payload')
    # Missing route and explicit auto are semantically the same legacy row.
    if table=='reminders' and row.get('delivery_route')=='auto':row.pop('delivery_route')
    return dict(event_id=e['event_id'],role='reminders',chat_id=cid,entity=table,row_id=key,revision=rev,payload=json.dumps(row,sort_keys=True,ensure_ascii=False,separators=(',',':')))


def encode(events):return json.dumps(events,sort_keys=True,ensure_ascii=False,separators=(',',':')).encode()


def critical_rows(events):
    """Keep current settings, recipients and delivery state needed for resuming.
    Old terminal deliveries are not an audit log. The newest sent/superseded
    message per recipient is retained for stale-button checks and cleanup.
    """
    keep=[];last={};uncertain={}
    for event in events:
        if event['entity']!='deliveries':keep.append(event);continue
        row=json.loads(event['payload']);state=row.get('state');key=(row.get('reminder_id'),row.get('target'))
        if state in ('pending','sending','sending_cancelled'):keep.append(event)
        elif state in ('sent','superseded','uncertain'):
            dest=uncertain if state=='uncertain' else last
            rank=(row.get('cycle',''),event['revision'],event['row_id'])
            if key not in dest or rank>dest[key][0]:dest[key]=(rank,event)
    return sorted(keep+[x[1] for x in last.values()]+[x[1] for x in uncertain.values()],key=lambda e:e['event_id'])


def journal_names(mega,path,missing=False):
    raw=_run(mega,['lsjson','--max-depth','1',path],missing_ok=missing,limit=8*1024*1024)
    listing=json.loads(raw) if raw else []
    if not isinstance(listing,list):raise ValueError('journal listing')
    names={}
    for item in listing:
        name=item.get('Path');size=item.get('Size');snap=isinstance(name,str) and SNAP.fullmatch(name)
        if item.get('IsDir') or not isinstance(name,str) or not (FILE.fullmatch(name) or snap) or type(size) is not int or not 0<size<=(SNAP_BYTES if snap else MAX_BYTES):raise ValueError('journal listing')
        if name in names and names[name]!=size:raise ValueError('duplicate journal object')
        names[name]=size
    return names


def read_object(mega,path,folder,name,size):
    expected=SNAP.fullmatch(name).group(2) if SNAP.fullmatch(name) else FILE.fullmatch(name).group(1)
    file=folder/name
    if file.is_file() and file.stat().st_size==size:
        raw=file.read_bytes()
        if hashlib.sha256(raw).hexdigest()==expected:return raw
    with tempfile.TemporaryDirectory(prefix='part_',dir=folder) as tmp:
        part=Path(tmp)/name;_run(mega,['copyto',path+'/'+name,str(part)])
        if not part.is_file() or part.stat().st_size!=size:raise ValueError('journal missing or truncated')
        raw=part.read_bytes()
        if hashlib.sha256(raw).hexdigest()!=expected:raise ValueError('journal checksum')
        part.replace(file);return raw


def snapshot_rows(raw,cid):
    obj=json.loads(raw)
    if not isinstance(obj,dict) or obj.get('version')!=2 or not isinstance(obj.get('events'),list) or not isinstance(obj.get('covered'),list):raise ValueError('journal batch')
    rows=[normal_event(e,cid) for e in obj['events']]
    if len({(e['entity'],e['row_id']) for e in rows})!=len(rows):raise ValueError('duplicate')
    covered=obj['covered']
    if any(not isinstance(n,str) or not FILE.fullmatch(n) for n in covered):raise ValueError('journal listing')
    return rows,set(covered)


def save_snapshot(mega,owner,cid,path,body):
    events=body.get('events');covered=body.get('covered',[])
    if not isinstance(events,list) or not isinstance(covered,list):raise ValueError('batch')
    events=[normal_event(e,cid) for e in events]
    if len({(e['entity'],e['row_id']) for e in events})!=len(events):raise ValueError('duplicate')
    if any(not isinstance(n,str) or not FILE.fullmatch(n) for n in covered):raise ValueError('journal listing')
    names=journal_names(mega,path,True);old=sorted(n for n in names if SNAP.fullmatch(n))
    # Only objects previously verified during recovery are eligible for removal.
    covered=sorted(set(covered)&set(names))
    rows=critical_rows(events)
    raw=encode({'version':2,'events':rows,'covered':covered})
    if len(raw)>SNAP_BYTES:raise ValueError('restore too large')
    digest=hashlib.sha256(raw).hexdigest()
    with tempfile.TemporaryDirectory(prefix='reminder_snapshot_') as tmp:
        folder=Path(tmp);verified=folder/'verify';verified.mkdir()
        if old and SNAP.fullmatch(old[-1]).group(2)==digest:
            name=old[-1];read_object(mega,path,verified,name,names[name]);kept=old[-2:]
        else:
            stamp=max(time.time_ns(),int(SNAP.fullmatch(old[-1]).group(1))+1 if old else 0)
            name=f's{stamp:020d}-{digest}.json';file=folder/name;file.write_bytes(raw)
            mega._upload([mega.rclone,'--ask-password=false','--retries=1','copyto',str(file),path+'/'+name])
            check=read_object(mega,path,verified,name,len(raw));snapshot_rows(check,cid)
            kept=old[-1:]+[name]
    # Archive exact known files only after read-back SHA-256 verification.
    # Sibling namespace is never scanned by normal reminder restore.
    archive=path.rsplit('/reminders_v1/',1)[0]+f'/reminders_archive_v1/{owner}/{cid}'
    failed=[]
    for stale in covered+[n for n in old if n not in kept]:
        try:_run(mega,['moveto',path+'/'+stale,archive+'/'+stale])
        except Exception:failed.append(stale)
    stale_names=set(covered)|{n for n in old if n not in kept}
    if stale_names:
        try:failed=sorted(stale_names & set(journal_names(mega,path)))
        except Exception:failed=sorted(stale_names) # retry until absence is verified
    LOG.info('Reminder MEGA compact chat=%s rows=%s kept=%s archived=%s cleanup_failed=%s',cid,len(rows),len(kept),len(stale_names)-len(failed),len(failed))
    return {'accepted':[e['event_id'] for e in events],'rejected':[],'covered':[n for n in failed if FILE.fullmatch(n)],'cleanup_pending':bool(failed)}


def operate(mega,owner,body):
    if not mega.enabled or not mega.remote_dir or mega._rclone_env is None:raise RuntimeError('MEGA not ready')
    root=f'finance24:{mega.remote_dir}/reminders_v1/{chat_id(owner)}'
    action=body.get('action')
    if action=='list':
        # A genuinely absent namespace can be created, never on an auth or
        # network failure. Verify the account root before creating a new parent.
        parent=f'finance24:{mega.remote_dir}'
        if not _run(mega,['lsf','--max-depth','1',parent],missing_ok=True,limit=4*1024*1024):
            _run(mega,['lsf','--max-depth','1','finance24:'],limit=4*1024*1024)
            _run(mega,['mkdir',parent])
            _run(mega,['lsf','--max-depth','1',parent],limit=4*1024*1024)
            LOG.info('Reminder MEGA configured parent verified or created')
        names=_lsf(mega,root,True)
        if not names:
            _run(mega,['mkdir',root]);names=_lsf(mega,root,True)
        if any(not CHAT.fullmatch(x) for x in names) or len(names)!=len(set(names)):raise ValueError('invalid chat directory')
        return {'chats':sorted(int(x) for x in names)}
    cid=chat_id(body.get('chat_id'));path=f'{root}/{cid}'
    if action=='snapshot':return save_snapshot(mega,owner,cid,path,body)
    if action=='events':
        events=body.get('events')
        if not isinstance(events,list) or not 1<=len(events)<=MAX_BATCH:raise ValueError('batch')
        normalized=sorted((normal_event(e,cid) for e in events),key=lambda e:e['event_id'])
        if len({e['event_id'] for e in normalized})!=len(normalized):raise ValueError('duplicate')
        raw=encode(normalized)
        if len(raw)>MAX_BYTES:raise ValueError('batch size')
        name=hashlib.sha256(raw).hexdigest()+'.json'
        with tempfile.TemporaryDirectory(prefix='reminder_backup_') as tmp:
            file=Path(tmp)/name;file.write_bytes(raw)
            mega._upload([mega.rclone,'--ask-password=false','--retries=1','copyto',str(file),f'{path}/{name}'])
        return {'accepted':[e['event_id'] for e in normalized],'rejected':[]}
    if action=='restore':
        latest={};conflicts=set();names=journal_names(mega,path)
        if not names:raise ValueError('journal listing')
        snapshots=sorted(n for n in names if SNAP.fullmatch(n));legacy={n for n in names if FILE.fullmatch(n)}
        if sum(names[n] for n in legacy)>128*1024*1024:raise ValueError('journal history too large')
        if getattr(mega,'restore_cache',None) is None:mega.restore_cache=tempfile.TemporaryDirectory(prefix='reminder_restore_')
        folder=Path(mega.restore_cache.name)/str(owner)/str(cid);folder.mkdir(parents=True,exist_ok=True)
        covered=set()
        def merge(events):
            for item in events:
                e=normal_event(item,cid);k=(e['entity'],e['row_id']);old=latest.get(k)
                if old and old['revision']==e['revision'] and old['payload']!=e['payload']:conflicts.add(k)
                if not old or e['revision']>old['revision']:latest[k]=e;conflicts.discard(k)
        if snapshots:
            name=snapshots[-1];rows,covered=snapshot_rows(read_object(mega,path,folder,name,names[name]),cid);merge(rows)
        pending=sorted(legacy-covered)
        LOG.info('Reminder MEGA restore chat=%s snapshots=%s legacy=%s',cid,len(snapshots),len(pending))
        for index,name in enumerate(pending,1):
            events=json.loads(read_object(mega,path,folder,name,names[name]))
            if not isinstance(events,list) or not 1<=len(events)<=MAX_BATCH:raise ValueError('journal batch')
            merge(events)
            if index%10==0 or index==len(pending):LOG.info('Reminder MEGA restore progress chat=%s verified=%s/%s',cid,index,len(pending))
        if conflicts:raise ValueError('conflicting revision')
        events=critical_rows(list(latest.values()))
        if len(encode(events))>SNAP_BYTES:raise ValueError('restore too large')
        shutil.rmtree(folder,ignore_errors=True)
        LOG.info('Reminder MEGA verified chat=%s rows=%s',cid,len(events))
        return {'events':events,'failed':[],'covered':sorted(legacy),'compact':bool(snapshots)}
    raise ValueError('action')
