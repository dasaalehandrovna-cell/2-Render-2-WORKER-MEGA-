"""Opt-in, one-way technical Google export. Separate worker and local event queue.
SQLite is authoritative. Only verified, committed module generations are eligible for offline restore.
"""
from contextlib import closing
import hashlib
import math
import re
import sqlite3
import tempfile
import shutil
from pathlib import Path
import json
import threading
import time
import urllib.parse
from html import escape
import critical_sql
import google_sheets as gs
import google_live as live
import ui

HOME='⚙️ Технические данные Google'
ENABLE='🟢 Включить тех. Google'; DISABLE='🔴 Выключить тех. Google'
STATE_TOGGLES=ui.switch_commands('Тех. Google')
KEY='google_technical_enabled'; BUTTONS={HOME,ENABLE,DISABLE,*STATE_TOGGLES}; SCREENS={'google_technical'}
from render_memory import Cache
STATUS=Cache(256); SESSIONS={}; DISABLED=set(); MANUAL_SCAN={}; BATCH=40; STARTED=False

def install(db):
    db.executescript('''
    CREATE TABLE IF NOT EXISTS google_tech_control(id INTEGER PRIMARY KEY CHECK(id=1),enabled INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS google_tech_pending(uid TEXT PRIMARY KEY,seq INTEGER NOT NULL,table_name TEXT NOT NULL,action TEXT NOT NULL,key_json TEXT NOT NULL,row_json TEXT NOT NULL,recorded_at TEXT NOT NULL);
    CREATE INDEX IF NOT EXISTS google_tech_seq ON google_tech_pending(seq);
    CREATE TRIGGER IF NOT EXISTS google_tech_capture AFTER INSERT ON critical_events
    WHEN EXISTS(SELECT 1 FROM google_tech_control WHERE id=1 AND enabled=1)
    BEGIN
    INSERT INTO google_tech_pending VALUES(lower(hex(randomblob(16))),NEW.id,NEW.table_name,NEW.action,NEW.key_json,NEW.row_json,NEW.recorded_at);
    END;
    ''')

def account_for(bot,cid):
    cid=int(cid)
    return (bot.STORE.finance_id(cid) if hasattr(bot.STORE,'finance_id') else cid) if cid>0 else bot.chat_owner(cid)

def enabled(bot,cid):
    account=account_for(bot,cid)
    return bool(account and bot.tenant_rules(account).get_setting(account,KEY,'0')=='1')

def view(bot,cid,screen):
    on=enabled(bot,cid)
    text='⚙️ <b>Техническое резервирование Google</b>\n\nСостояние: '+('✅ включено' if on else '❌ выключено')
    text+='\nТехнические строки SQLite, настройки, пересылка и отдельный журнал изменений. Включает личный чат и группы, закреплённые за вашим аккаунтом. Финансовые таблицы работают независимо.\nВосстановление возможно в отдельный каталог только из подтверждённого снимка TECH; рабочие базы не заменяются.'
    if STATUS.get(cid):text+='\n'+escape(STATUS[cid])
    return text,ui.keyboard([[ui.switch_caption('Тех. Google',on)],['⬅️ Google Excel','⚙️ Настройки']])

def handle(bot,cid,uid,txt):
    if txt not in BUTTONS:return False
    if int(cid)<=0 or int(cid)!=int(uid):return True
    cid=int(cid)
    if txt==HOME:
        bot.STORE.clear_state(cid,uid);bot.set_screen(cid,'google_technical');return True
    if bot.STORE.panel(cid).get('view_screen')=='google_technical':
        account=account_for(bot,cid)
        bot.tenant_rules(account).set_setting(account,KEY,'1' if STATE_TOGGLES.get(txt,txt==ENABLE) else '0')
        bot.MEGA.mark_dirty();bot.set_screen(cid,'google_technical')
    return True

def canonical(value):return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'))
def key_of(row,pks):return canonical({k:row[k] for k in pks})
def sqlname(name):return critical_sql._ident(name)

def schema(db,table):
    cols=db.execute('PRAGMA table_info('+sqlname(table)+')').fetchall()
    return [r[1] for r in cols],[r[1] for r in sorted(cols,key=lambda r:r[5]) if r[5]]

META_COLS=['schema','scope','baseline_utc','coverage','restore']

def row_hash(signature):return int.from_bytes(hashlib.sha256(signature.encode('utf-8')).digest(),'big')

def fingerprint(index):
    total=0;count=0
    for _,sig,status in index.values():
        if status=='Активно':total^=row_hash(sig);count+=1
    return {'count':count,'sha256_xor':format(total,'064x')}

class Rows:
    """Stable row keys, no append retry ambiguity, no writes to foreign tabs."""
    def __init__(self,client,sid,scope,kind,cols):
        self.cols=cols;self.sheet=live.ManagedSheet(client,sid,scope,'TECH · '+scope+' · '+kind,'tech:'+kind,['Ключ','Статус']+cols)
        if self.sheet.read('A2:'+live.col(len(cols)+1)+'2')!=[['Ключ','Статус']+cols]:raise gs.GoogleError('Структура технической вкладки изменена.')
        from render_memory import SpillIndex
        self.index=SpillIndex();self.next=3
        for start in range(3,self.sheet.rows+1,500):
            for n,row in enumerate(self.sheet.read(f'A{start}:{live.col(len(cols)+1)}{min(start+499,self.sheet.rows)}'),start):
                row=live.pad(row,len(cols)+2)
                if not row[0]:
                    if any(x!='' for x in row):raise gs.GoogleError('Техническая строка без ключа.')
                    continue
                if row[0] in self.index:raise gs.GoogleError('Повтор технического ключа.')
                if row[1] not in ('Активно','Удалено'):raise gs.GoogleError('Неизвестный статус технической строки.')
                self.index[row[0]]=(n,canonical(row),row[1]);self.next=max(self.next,n+1)
        proof=fingerprint(self.index);self.count=proof['count'];self.digest=int(proof['sha256_xor'],16)
    def proof(self):return {'count':self.count,'sha256_xor':format(self.digest,'064x')}
    def apply(self,changes,guard):
        req=[];checks=[];updates={};n=self.next
        for key,values in changes.items():
            old=self.index.get(key)
            if values is None and (not old or old[2]=='Удалено'):continue
            row=[key,'Удалено' if values is None else 'Активно']+(['']*len(self.cols) if values is None else values)
            sig=canonical(row)
            if old and old[1]==sig:continue
            pos=old[0] if old else n
            if not old:n+=1
            if pos<=self.sheet.rows:checks.append((pos,key if old else ''))
            req.append(live.cells(self.sheet.gid,pos,0,row));updates[key]=(pos,sig,row[1])
        if not req:return
        guard()
        if checks:
            q=[('valueRenderOption','UNFORMATTED_VALUE')]+[('ranges',f"'{self.sheet.title}'!A{pos}:A{pos}") for pos,_ in checks]
            out=self.sheet.client.call(self.sheet.sid,'/values:batchGet?'+urllib.parse.urlencode(q)).get('valueRanges',[])
            if len(out)!=len(checks):raise gs.GoogleError('Не подтверждены адреса технических строк.')
            for item,(_,expected) in zip(out,checks):
                vals=item.get('values',[])
                if (vals[0][0] if vals and vals[0] else '')!=expected:raise gs.GoogleError('Технические строки перемещены.')
        guard();self.sheet.write(req,maxrow=n-1,maxcol=len(self.cols)+2)
        for key,(_,sig,status) in updates.items():
            old=self.index.get(key)
            if old and old[2]=='Активно':self.digest^=row_hash(old[1]);self.count-=1
            if status=='Активно':self.digest^=row_hash(sig);self.count+=1
        self.index.update(updates);self.next=n

def values(row,cols):
    # Encode each SQL scalar in its own cell, losslessly (including NULL and large IDs).
    return [canonical(row[c]) for c in cols]

class Module:
    def __init__(self,connect,client,sid,scope,module):
        self.connect=connect;self.client=client;self.sid=sid;self.scope=scope;self.module=module;self.tables={};self.journal=None;self.initial=False;self.complete=set();self.progress=None;self.retry=0;self.control_ready=False;self.meta=None;self.ready_seq=None;self.invalidated=False
    def invalidate(self,guard):
        if self.invalidated:return
        guard()
        self.meta=Rows(self.client,self.sid,self.scope,self.module+'_META',META_COLS)
        self.meta.apply({'baseline':['2',self.scope,'','','IN_PROGRESS']},guard)
        self.invalidated=True;self.ready_seq=None
    def commit_if_drained(self,guard):
        if not self.initial:return
        # No network during the read transaction. A later mutation creates a
        # pending event; next pass invalidates this generation before writing.
        from critical_recovery import seq_checkpoint
        with closing(self.connect()) as db:
            db.execute('BEGIN')
            if db.execute('SELECT 1 FROM google_tech_pending LIMIT 1').fetchone():return
            cursor=seq_checkpoint(db);db.execute('COMMIT')
        if self.ready_seq==cursor:return
        self.invalidate(guard)
        proof={'module':self.module,'checkpoint':cursor,'tables':{name:self.table(name)[0].proof() for name in critical_sql.BUSINESS_TABLES[self.module]}}
        self.meta.apply({'baseline':['2',self.scope,time.strftime('%Y-%m-%dT%H:%M:%SZ',time.gmtime()),canonical(proof),'READY']},guard)
        self.ready_seq=cursor;self.invalidated=False
    def table(self,name):
        if name not in critical_sql.BUSINESS_TABLES[self.module]:raise ValueError('Unknown technical table')
        if name not in self.tables:
            with closing(self.connect()) as db:cols,pks=schema(db,name)
            self.tables[name]=(Rows(self.client,self.sid,self.scope,self.module+'_'+name,cols),cols,pks)
        return self.tables[name]
    def current(self,db,name,pks,key):
        data=json.loads(key)
        if set(data)!=set(pks):raise ValueError('Invalid technical key')
        return db.execute('SELECT * FROM '+sqlname(name)+' WHERE '+' AND '.join(sqlname(p)+' IS ?' for p in pks),[data[p] for p in pks]).fetchone()
    def reconcile(self,guard):
        """One bounded page per pass, resume without restarting completed tables."""
        guard()
        self.invalidate(guard)
        if not self.control_ready:
            with closing(self.connect()) as db:db.execute('INSERT INTO google_tech_control VALUES(1,1) ON CONFLICT(id) DO UPDATE SET enabled=1 WHERE enabled!=1')
            self.control_ready=True
        names=critical_sql.BUSINESS_TABLES[self.module]
        name=next((x for x in names if x not in self.complete),None)
        if name is None:self.initial=True;return
        try:
            tab,cols,pks=self.table(name);pk=','.join(map(sqlname,pks))
            if self.progress is None:
                with closing(self.connect()) as db:
                    last=db.execute('SELECT '+pk+' FROM '+sqlname(name)+' ORDER BY '+','.join(sqlname(p)+' DESC' for p in pks)+' LIMIT 1').fetchone()
                self.progress={'after':None,'upper':list(last) if last else None,'remaining':None,'scan':bool(last)}
            p=self.progress
            if p['scan']:
                placeholders=','.join('?' for _ in pks);where='('+pk+') <= ('+placeholders+')';args=list(p['upper'])
                if p['after'] is not None:where+=' AND ('+pk+') > ('+placeholders+')';args+=p['after']
                with closing(self.connect()) as db:rows=db.execute('SELECT * FROM '+sqlname(name)+' WHERE '+where+' ORDER BY '+pk+' LIMIT ?',args+[BATCH]).fetchall()
                if rows:
                    changes={key_of(r,pks):values(r,cols) for r in rows};tab.apply(changes,guard);p['after']=[rows[-1][k] for k in pks]
                    if len(rows)==BATCH:return
                p['scan']=False
            from itertools import islice
            if p['remaining'] is None:p['remaining']=iter(tab.index)
            keys=list(islice(p['remaining'],BATCH))
            if keys:
                with closing(self.connect()) as db:
                    changes={}
                    for key in keys:
                        row=self.current(db,name,pks,key);changes[key]=values(row,cols) if row else None
                tab.apply(changes,guard)
                if len(keys)==BATCH:return
            self.complete.add(name);self.progress=None
            if len(self.complete)==len(names):
                guard()
                self.journal=Rows(self.client,self.sid,self.scope,self.module+'_CRITICAL',['seq','table','action','key','row','utc'])
                guard()
                self.initial=True
                self.commit_if_drained(guard)
        except Exception:
            # A network result may be ambiguous. Reindex only the failed table next time.
            self.tables.pop(name,None);self.complete.discard(name);self.progress=None;raise
    def drain(self,guard):
        with closing(self.connect()) as db:events=db.execute('SELECT * FROM google_tech_pending ORDER BY seq,uid LIMIT ?', (BATCH,)).fetchall()
        if not events:
            self.commit_if_drained(guard);return 0
        self.invalidate(guard)
        groups={}
        for e in events:groups.setdefault(e['table_name'],set()).add(canonical(json.loads(e['key_json'])))
        for name,keys in groups.items():
            guard();tab,cols,pks=self.table(name)
            with closing(self.connect()) as db:
                changes={}
                for key in keys:
                    row=self.current(db,name,pks,key);changes[key]=values(row,cols) if row else None
            tab.apply(changes,guard)
        guard()
        if self.journal is None:self.journal=Rows(self.client,self.sid,self.scope,self.module+'_CRITICAL',['seq','table','action','key','row','utc'])
        self.journal.apply({e['uid']:[str(e['seq']),e['table_name'],e['action'],e['key_json'],e['row_json'],e['recorded_at']] for e in events},guard)
        with closing(self.connect()) as db:db.executemany('DELETE FROM google_tech_pending WHERE uid=?',[(e['uid'],) for e in events])
        self.commit_if_drained(guard)
        return len(events)

def connectors(bot,cid):return {'finance':lambda:bot.STORE.connect(cid),'forwarding':lambda:bot.tenant_rules(account_for(bot,cid) or cid).connect(cid),'ui':lambda:bot.STORE.connect(cid,'ui')}

def sync_chat(bot,cid,sid):
    from storage import BUSINESS_SCOPE
    if cid>0 and hasattr(bot.STORE,'finance_id') and bot.STORE.finance_id(cid)!=cid:return
    token=BUSINESS_SCOPE.set((bot.STORE,int(cid),int(cid)))
    try:return _sync_chat(bot,cid,sid)
    finally:BUSINESS_SCOPE.reset(token)


def _sync_chat(bot,cid,sid):
    import google_menu as gm
    account=account_for(bot,cid)
    def guard():
        if cid>0 and hasattr(bot,'business_id') and bot.business_id(cid)!=cid:raise gs.GoogleError('Контур владельца изменился.')
        if not account or account_for(bot,cid)!=account or not enabled(bot,cid) or gm.target(bot,account)!=sid:raise gs.GoogleError('Технический режим выключен или привязка изменена.')
    guard();key=(cid,sid);botid=str(getattr(bot,'BOT_TOKEN','')).partition(':')[0];scope=f'{botid if botid.isdecimal() else bot.BUILD_NAME}_{cid}'
    modules=SESSIONS.get(key)
    if modules is None:
        client=gs.Client();modules=SESSIONS[key]={name:Module(connect,client,sid,scope,name) for name,connect in connectors(bot,cid).items()}
    errors=[]
    if cid>0:
        try:scan_manual_once(bot,cid,guard)
        except Exception as exc:bot.LOG.warning('Google manual fields scan failed chat=%s type=%s',cid,type(exc).__name__)
    for m in modules.values():
        if time.monotonic()<m.retry:continue
        try:
            if not m.initial:m.reconcile(guard)
            if m.initial:m.drain(guard)
            for tab,_,_ in m.tables.values():tab.index.release_memory()
            for tab in (m.journal,m.meta):
                if tab is not None:tab.index.release_memory()
        except Exception as exc:
            # Reset row indexes after ambiguous writes; keep completed baseline pages.
            if m.initial:m.tables.clear();m.journal=None;m.meta=None;m.invalidated=False;m.ready_seq=None
            m.retry=time.monotonic()+60;errors.append(type(exc).__name__)
            bot.LOG.warning('Google technical module failed chat=%s module=%s type=%s',cid,m.module,type(exc).__name__)
    STATUS[cid]=('⚠️ Ошибка Google, повтор через минуту.' if errors else
                 '✅ Подтверждённые снимки TECH; журнал с момента включения.' if all(m.initial and m.ready_seq is not None for m in modules.values()) else
                 '⏳ Первичная сверка технических таблиц порциями.')

def run_once(bot):
    from render_memory import capacity_available
    if not capacity_available():return
    import google_menu as gm
    ids={int(bot.OWNER_ID)} if bot.OWNER_ID else set()
    for path in bot.STORE.root.glob('chat_*'):
        try:cid=int(path.name[5:])
        except ValueError:continue
        if (path/'forwarding.sqlite3').is_file():ids.add(cid)
    for cid in sorted(ids):
        if cid>0 and hasattr(bot.STORE,"finance_id") and bot.STORE.finance_id(cid)!=cid:
            for key in list(SESSIONS):
                if key[0]==cid:SESSIONS.pop(key,None)
            MANUAL_SCAN.pop(cid,None)
            continue
        try:
            account=account_for(bot,cid)
            sid=gm.target(bot,account) if account and enabled(bot,cid) else ''
            if not sid:
                if cid in DISABLED:continue
                # Only existing databases: avoid creating an unused finance DB.
                for name,connect in connectors(bot,cid).items():
                    if not (bot.STORE.root/f'chat_{cid}'/(name+'.sqlite3')).is_file():continue
                    with closing(connect()) as db:db.execute('UPDATE google_tech_control SET enabled=0 WHERE id=1 AND enabled=1')
                for k in list(SESSIONS):
                    if k[0]==cid:SESSIONS.pop(k,None)
                MANUAL_SCAN.pop(cid,None)
                DISABLED.add(cid)
                continue
            DISABLED.discard(cid)
            for k in list(SESSIONS):
                if k[0]==cid and k[1]!=sid:SESSIONS.pop(k,None)
            sync_chat(bot,cid,sid)
        except Exception as exc:
            STATUS[cid]='❌ '+(str(exc) if isinstance(exc,gs.GoogleError) else type(exc).__name__)
            for k in list(SESSIONS):
                if k[0]==cid:SESSIONS.pop(k,None)
            bot.LOG.warning('Google technical failed chat=%s type=%s',cid,type(exc).__name__)

def start(bot):
    global STARTED
    if STARTED or not gs.service_email():return
    STARTED=True
    def loop():
        while True:
            try:run_once(bot)
            except Exception as exc:bot.LOG.warning('Google technical scheduler: %s',type(exc).__name__)
            time.sleep(30)
    threading.Thread(target=loop,daemon=True,name='google-technical').start()


def manual_cells(store,cid,sid,title,old,managed):
    """Capture only user-owned numeric inputs; never copy managed reserve/rate."""
    cid=store.finance_id(cid) if hasattr(store,'finance_id') else cid
    path=store.root/f'chat_{int(cid)}'/'forwarding.sqlite3'
    if not path.is_file():return {}
    with closing(sqlite3.connect(f'file:{path}?mode=ro',uri=True)) as db:
        row=db.execute('SELECT value FROM settings WHERE key=?',(KEY,)).fetchone()
    if not row or row[0]!='1':return {}
    with closing(store.connect(cid,'ui')) as db:
        db.execute('BEGIN IMMEDIATE')
        for key,values_ in old.items():
            if key.split(':',1)[0] not in ('people','reserve','rate') or key in managed:continue
            value=values_[3] if len(values_)>3 else ''
            if isinstance(value,(float,int)) and not isinstance(value,bool) and math.isfinite(value):
                db.execute('INSERT INTO google_manual_cells VALUES(?,?,?,?) ON CONFLICT(spreadsheet,sheet,row_key) DO UPDATE SET value=excluded.value WHERE value IS NOT excluded.value',(sid,title,key,value))
            elif value=='':db.execute('DELETE FROM google_manual_cells WHERE spreadsheet=? AND sheet=? AND row_key=?',(sid,title,key))
        saved=dict(db.execute('SELECT row_key,value FROM google_manual_cells WHERE spreadsheet=? AND sheet=?',(sid,title)))
        db.execute('COMMIT')
    return saved


def scan_manual_once(bot,cid,guard):
    """Optional read-only pass: one owned Mode 2 sheet per minute.
    Capture numeric hand-entered fields even when no finance rows change.
    """
    import google_menu as gm
    import google_auto as auto
    from google_weekly import SUFFIX
    sid=gm.target(bot,cid,2)
    if not sid:return
    now=time.monotonic();state=MANUAL_SCAN.get(cid)
    if state and state['sid']==sid and now<state['next']:return
    guard()
    if not state or state['sid']!=sid or now-state['listed']>300:
        client=gs.Client();scope=auto.scope_for(bot,cid);prefix=f'Переправа · {scope} · '
        sheets=[]
        for item in client.call(sid,'?fields=sheets.properties(sheetId,title,gridProperties(rowCount,columnCount))').get('sheets',[]):
            p=item['properties'];title=p.get('title','')
            identity=gs.operations_identity(scope,title)
            if not identity:continue
            kind,legacy_title=identity
            sheets.append((title,kind,int(p['gridProperties']['rowCount']),legacy_title))
        oldpos=state.get('pos',0) if state and state['sid']==sid else 0
        state={'sid':sid,'client':client,'scope':scope,'sheets':sorted(sheets),'listed':now,'next':now+60,'pos':oldpos};MANUAL_SCAN[cid]=state
    else:state['next']=now+60
    if not state['sheets']:return
    title,kind,rows,legacy_title=state['sheets'][state['pos']%len(state['sheets'])];state['pos']+=1
    if rows>7000:return
    client=state['client'];scope=state['scope']
    def read(rg):
        path="'"+title.replace("'","''")+"'!"+rg
        return client.call(sid,'/values/'+urllib.parse.quote(path,safe='')+'?valueRenderOption=FORMULA').get('values',[])
    marker='Pereprava managed v1 '+hashlib.sha256(f'{sid}:{scope}:{kind}'.encode()).hexdigest()[:24]
    if read('A1:A1')!=[[marker]]:return
    old={};managed=set()
    for start in range(3,rows+1,500):
        for row in read(f'A{start}:D{min(rows,start+499)}'):
            key=str(row[0]) if row else ''
            if key.split(':',1)[0] not in ('people','reserve','rate'):continue
            if key in old:raise gs.GoogleError('Duplicate manual row')
            old[key]=row
            if len(row)>2 and (' · цель (бот)' in str(row[2]) or ' · бот' in str(row[2]) or 'blue venta' in str(row[2])):managed.add(key)
    guard()
    if gm.target(bot,cid,2)==sid:manual_cells(bot.STORE,cid,sid,legacy_title,old,managed)


def _remote_rows(client,sid,scope,kind,cols,metadata):
    """Strictly read existing sheets. No ManagedSheet constructor, no remote writes."""
    title='TECH · '+scope+' · '+kind
    matches=[p for p in metadata if p.get('title')==title]
    if len(matches)!=1:raise gs.GoogleError('TECH: не найден подтверждённый лист '+kind)
    p=matches[0];rows=int(p['gridProperties']['rowCount'])
    if not 2<=rows<=150500:raise gs.GoogleError('TECH: недопустимый размер листа')
    def read(rg):
        path="'"+title.replace("'","''")+"'!"+rg
        return client.call(sid,'/values/'+urllib.parse.quote(path,safe='')+'?valueRenderOption=UNFORMATTED_VALUE').get('values',[])
    marker='Pereprava managed v1 '+hashlib.sha256(f'{sid}:{scope}:tech:{kind}'.encode()).hexdigest()[:24]
    if read('A1:A1')!=[[marker]] or read('A2:'+live.col(len(cols)+1)+'2')!=[['Ключ','Статус']+cols]:
        raise gs.GoogleError('TECH: неверная принадлежность или схема листа '+kind)
    seen=set()
    for start in range(3,rows+1,200):
        for row in read(f'A{start}:{live.col(len(cols)+1)}{min(start+199,rows)}'):
            row=live.pad(row,len(cols)+2)
            if not row[0]:
                if any(x!='' for x in row):raise gs.GoogleError('TECH: строка без ключа')
                continue
            if not isinstance(row[0],str) or row[0] in seen or row[1] not in ('Активно','Удалено'):raise gs.GoogleError('TECH: неверный ключ или статус')
            seen.add(row[0])
            if row[1]=='Активно':yield row


def restore_verified(client,sid,scope,cid,output_dir):
    """Explicit offline restore to a NEW tree, verified per-module generations.

    Never combines with a live MEGA journal or silently overwrites local data.
    The user must stop the bot and choose a fresh MEGA namespace when deploying.
    """
    from storage import Storage
    from forwarding_sql import ForwardStore
    from critical_recovery import seq_checkpoint, rebuild_finance
    cid=int(cid);sid=gs.sheet_id(sid)
    if not re.fullmatch(r'[A-Za-z0-9_-]+',scope) or not scope.endswith('_'+str(cid)):raise gs.GoogleError('TECH: неверный scope чата')
    out=Path(output_dir).resolve()
    if out.exists():raise FileExistsError('Output must be a new directory')
    out.parent.mkdir(parents=True,exist_ok=True)
    stage=Path(tempfile.mkdtemp(prefix='.tech_restore_',dir=out.parent))
    def metadata():return [x['properties'] for x in client.call(sid,'?fields=sheets.properties(sheetId,title,gridProperties(rowCount,columnCount))').get('sheets',[])]
    meta=metadata()
    def manifest(module):
        rows=list(_remote_rows(client,sid,scope,module+'_META',META_COLS,meta))
        if len(rows)!=1 or rows[0][:4]!=['baseline','Активно','2',scope] or rows[0][-1]!='READY':raise gs.GoogleError('TECH: модуль не готов к восстановлению: '+module)
        proof=json.loads(rows[0][-2])
        if proof.get('module')!=module or type(proof.get('checkpoint')) is not int or proof['checkpoint']<0 or set(proof.get('tables',{}))!=set(critical_sql.BUSINESS_TABLES[module]):raise gs.GoogleError('TECH: неверный манифест')
        return rows[0],proof
    try:
        store=Storage(stage);forward=ForwardStore(stage,cid);manifests={}
        # Read proof before data, and again after all downloads. No mixed generations.
        for module in critical_sql.BUSINESS_TABLES:manifests[module]=manifest(module)
        for module,(original,proof) in manifests.items():
            conn=forward.connect(cid) if module=='forwarding' else store.connect(cid,module)
            with closing(conn) as db:
                # Fresh schemas are trusted code; never run SQL from Sheets.
                for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type='trigger'").fetchall():db.execute('DROP TRIGGER '+sqlname(name))
                db.execute('PRAGMA foreign_keys=OFF');db.execute('BEGIN IMMEDIATE')
                try:
                    for table in critical_sql.BUSINESS_TABLES[module]:
                        cols,pks=schema(db,table);db.execute('DELETE FROM '+sqlname(table));count=0;digest=0
                        for raw in _remote_rows(client,sid,scope,module+'_'+table,cols,meta):
                            values_=[json.loads(x) for x in raw[2:]]
                            if any(isinstance(v,(dict,list)) or (isinstance(v,float) and not math.isfinite(v)) for v in values_):raise gs.GoogleError('TECH: недопустимое SQL значение')
                            record=dict(zip(cols,values_))
                            if key_of(record,pks)!=raw[0]:raise gs.GoogleError('TECH: ключ строки не совпадает')
                            db.execute('INSERT INTO '+sqlname(table)+' ('+','.join(map(sqlname,cols))+') VALUES('+','.join('?' for _ in cols)+')',values_)
                            count+=1;digest^=row_hash(canonical(raw))
                        if proof['tables'][table]!={'count':count,'sha256_xor':format(digest,'064x')}:raise gs.GoogleError('TECH: контрольная сумма не совпадает: '+table)
                    if module=='finance':rebuild_finance(db)
                    if module=='ui':critical_sql.apply_ui_preferences(db)
                    db.execute('DELETE FROM critical_events');db.execute("DELETE FROM sqlite_sequence WHERE name='critical_events'");db.execute("INSERT INTO sqlite_sequence VALUES('critical_events',?)",(proof['checkpoint'],))
                    if db.execute('PRAGMA foreign_key_check').fetchone():raise gs.GoogleError('TECH: нарушены связи SQL')
                    db.execute('COMMIT')
                except Exception:
                    db.execute('ROLLBACK');raise
                if db.execute('PRAGMA integrity_check').fetchone()[0]!='ok':raise gs.GoogleError('TECH: повреждена SQLite')
        for module,(original,_) in manifests.items():
            if manifest(module)[0]!=original:raise gs.GoogleError('TECH: снимок изменился при чтении, повторите')
        # Reopen each restored file through normal bootstrap to reinstall triggers.
        store=Storage(stage);forward=ForwardStore(stage,cid)
        for module in critical_sql.BUSINESS_TABLES:
            with closing(forward.connect(cid) if module=='forwarding' else store.connect(cid,module)) as db:
                db.execute('PRAGMA wal_checkpoint(TRUNCATE)')
        if out.exists():raise FileExistsError('Output appeared during restore')
        stage.rename(out)
        return {module:proof['checkpoint'] for module,(_,proof) in manifests.items()}
    finally:
        if stage.exists():shutil.rmtree(stage,ignore_errors=True)


if __name__=='__main__':
    import argparse
    parser=argparse.ArgumentParser(description='Offline verified Google TECH recovery. Output must not exist.')
    parser.add_argument('--restore',action='store_true',required=True)
    parser.add_argument('--spreadsheet',required=True);parser.add_argument('--scope',required=True)
    parser.add_argument('--chat-id',required=True,type=int);parser.add_argument('--output-dir',required=True)
    args=parser.parse_args()
    print(restore_verified(gs.Client(),args.spreadsheet,args.scope,args.chat_id,args.output_dir))
