"""One-way managed Google projections. SQLite stays authoritative.
Coalesced dirty keys are local-only; no cloud IO in SQL transactions.
"""
from contextlib import closing
from datetime import date, timedelta
import hashlib
import json
import secrets
import time
import urllib.parse
import google_sheets as gs

BATCH=40
HEAD=['Дата','Валюта','Сумма','Описание','Статья','ID операции','Неясное число','Статус']

def install(db):
    db.executescript('''
    CREATE TABLE IF NOT EXISTS google_report_state(spreadsheet TEXT,scope TEXT,kind TEXT,signature TEXT NOT NULL,scale INTEGER NOT NULL DEFAULT 0,PRIMARY KEY(spreadsheet,scope,kind)) WITHOUT ROWID;
    CREATE TABLE IF NOT EXISTS google_tab_binding(spreadsheet TEXT NOT NULL,scope TEXT NOT NULL,kind TEXT NOT NULL,gid INTEGER NOT NULL,PRIMARY KEY(spreadsheet,scope,kind)) WITHOUT ROWID;
    CREATE TABLE IF NOT EXISTS google_live_control(id INTEGER PRIMARY KEY CHECK(id=1), enabled INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS google_live_dirty(uid TEXT PRIMARY KEY, version INTEGER NOT NULL) WITHOUT ROWID;
    CREATE TABLE IF NOT EXISTS google_week_dirty(day_key TEXT PRIMARY KEY, version INTEGER NOT NULL) WITHOUT ROWID;
    ''')
    for event, refs in [('INSERT',['NEW']),('UPDATE',['OLD','NEW']),('DELETE',['OLD'])]:
        body=''
        for ref in refs:
            # An ordinary edit dirties the UID and date once; only a move also
            # dirties the old date/identity. No redundant queue writes.
            uid_where=' WHERE OLD.uid IS NOT NEW.uid' if event=='UPDATE' and ref=='OLD' else ''
            day_where=' WHERE OLD.day_key IS NOT NEW.day_key' if event=='UPDATE' and ref=='OLD' else ''
            body+=f'''INSERT INTO google_live_dirty SELECT {ref}.uid,1{uid_where or ' WHERE 1'} ON CONFLICT(uid) DO UPDATE SET version=version+1;
            INSERT INTO google_week_dirty(day_key,version) SELECT {ref}.day_key,1{day_where or ' WHERE 1'} ON CONFLICT(day_key) DO UPDATE SET version=version+1;'''
        when='EXISTS(SELECT 1 FROM google_live_control WHERE id=1 AND enabled=1)'
        if event=='UPDATE':
            when+=' AND ('+' OR '.join(f'OLD.{col} IS NOT NEW.{col}' for col in ('uid','day_key','currency','amount_minor','note','category_id','ambiguous'))+')'
        db.execute(f'CREATE TRIGGER IF NOT EXISTS google_live_{event.lower()} AFTER {event} ON ledger WHEN {when} BEGIN {body} END')
    db.execute('''CREATE TRIGGER IF NOT EXISTS google_live_category AFTER UPDATE OF name ON categories
    WHEN OLD.name IS NOT NEW.name AND EXISTS(SELECT 1 FROM google_live_control WHERE id=1 AND enabled=1)
    BEGIN
    INSERT INTO google_live_dirty SELECT uid,1 FROM ledger WHERE category_id=NEW.id ON CONFLICT(uid) DO UPDATE SET version=version+1;
    INSERT INTO google_week_dirty(day_key,version) SELECT DISTINCT day_key,1 FROM ledger WHERE category_id=NEW.id ON CONFLICT(day_key) DO UPDATE SET version=version+1;
    END''')

SELECT='''SELECT l.id,l.uid,l.day_key,l.currency,l.amount_minor,l.note,COALESCE(c.name,'') AS category,l.ambiguous FROM ledger l LEFT JOIN categories c ON c.id=l.category_id'''
def record(r):
    return [r['day_key'],r['currency'],r['amount_minor']/100,r['note'],r['category'],r['uid'],'Да' if r['ambiguous'] else '', '']

def col(n):
    out=''; n+=1
    while n:n,m=divmod(n-1,26);out=chr(65+m)+out
    return out

def pad(r,n):return list(r)+['']*max(0,n-len(r))
def digest(row):return hashlib.sha256(json.dumps(pad(row,8)[:8],ensure_ascii=False,separators=(',',':')).encode()).digest()
def normalized(row):
    r=pad(row,8)[:8]
    if r[2]!='':r[2]=float(r[2])
    return r

def cells(gid,row,col0,values,notes=None):
    vals=[gs._cell(v) for v in values]
    if notes:
        for i,n in notes.items():vals[i]['note']=n
    return {'updateCells':{'start':{'sheetId':gid,'rowIndex':row-1,'columnIndex':col0},'rows':[{'values':vals}],'fields':'userEnteredValue,note'}}

def binding(store,cid,sid,scope,kind):
    if store is None:return None
    with closing(store.connect(cid)) as db:
        # Also works with a database that has already been opened before upgrade.
        db.execute('CREATE TABLE IF NOT EXISTS google_tab_binding(spreadsheet TEXT NOT NULL,scope TEXT NOT NULL,kind TEXT NOT NULL,gid INTEGER NOT NULL,PRIMARY KEY(spreadsheet,scope,kind)) WITHOUT ROWID')
        row=db.execute('SELECT gid FROM google_tab_binding WHERE spreadsheet=? AND scope=? AND kind=?',(sid,str(scope),kind)).fetchone()
        return row[0] if row else None

def bind(store,cid,sid,scope,kind,gid):
    if store is None:return
    with closing(store.connect(cid)) as db:
        db.execute('INSERT INTO google_tab_binding(spreadsheet,scope,kind,gid) VALUES(?,?,?,?) ON CONFLICT(spreadsheet,scope,kind) DO UPDATE SET gid=excluded.gid WHERE gid IS NOT excluded.gid',(sid,str(scope),kind,gid))

def resolve_owned(client,sid,scope,kind,title,legacy_title,properties,gid=None):
    """Resolve by stable ID, exact name or unique marker; never overwrite foreign tabs."""
    marker='Pereprava managed v1 '+hashlib.sha256(f'{sid}:{scope}:{kind}'.encode()).hexdigest()[:24]
    archived='Pereprava archived '+marker.split()[-1]
    def markers(props):
        ranges=["'"+p['title'].replace("'","''")+"'!A1:A1" for p in props]
        if hasattr(client,'batch_values'):return client.batch_values(sid,ranges)
        return [client.call(sid,'/values/'+urllib.parse.quote(r,safe='')+'?valueRenderOption=UNFORMATTED_VALUE').get('values',[]) for r in ranges]
    bound=next((p for p in properties if p['sheetId']==gid),None)
    if bound:
        v=markers([bound])[0]
        if v==[[marker]]:return bound
        if v!=[[archived]]:raise gs.GoogleError('Вкладка не принадлежит этому отчёту. Запись остановлена.')
    named=[p for p in properties if p['title'] in (title,legacy_title)]
    if len(named)>1:raise gs.GoogleError('Две вкладки с одинаковой идентичностью; объединение запрещено.')
    if named:
        if markers(named)==[[[marker]]]:return named[0]
        raise gs.GoogleError('Вкладка не принадлежит этому отчёту. Запись остановлена.')
    # Lost binding or renamed tab: discover only on cold admission, not on hot writes.
    found=[]
    for offset in range(0,len(properties),30):
        batch=properties[offset:offset+30]
        found.extend(p for p,v in zip(batch,markers(batch)) if v==[[marker]])
    if len(found)>1:raise gs.GoogleError('Несколько вкладок с одним маркером. Запись остановлена.')
    if found:return found[0]
    if bound:raise gs.GoogleError('Архивная вкладка найдена, но новая отсутствует.')
    return None

def report_state(store,cid,sid,scope,kind):
    with closing(store.connect(cid)) as db:
        row=db.execute('SELECT signature,scale FROM google_report_state WHERE spreadsheet=? AND scope=? AND kind=?',(sid,str(scope),kind)).fetchone()
        return tuple(row) if row else None


def save_report_state(store,cid,sid,scope,kind,signature,scale=0):
    with closing(store.connect(cid)) as db:
        db.execute('INSERT INTO google_report_state VALUES(?,?,?,?,?) ON CONFLICT(spreadsheet,scope,kind) DO UPDATE SET signature=excluded.signature,scale=excluded.scale WHERE signature IS NOT excluded.signature OR scale IS NOT excluded.scale',(sid,str(scope),kind,signature,int(scale)))


def grid_rows(block):
    out=[]
    for row in block.get('rowData',[]):
        vals=[next(iter(cell.get('userEnteredValue',{}).values()),'') for cell in row.get('values',[])]
        while vals and vals[-1]=='':vals.pop()
        out.append(vals)
    while out and not out[-1]:out.pop()
    return out


def grid_cell(sheet,row,col):
    for block in sheet.get('data',[]):
        r=row-block.get('startRow',0);c=col-block.get('startColumn',0);rows=block.get('rowData',[])
        if 0<=r<len(rows) and c>=0:
            values=rows[r].get('values',[])
            if c<len(values):return next(iter(values[c].get('userEnteredValue',{}).values()),'')
    return ''


class ManagedSheet:
    def __init__(self,client,sid,cid,title,kind,header,legacy_title=None,store=None,finance_cid=None,prefetch=False):
        self.client=client;self.sid=sid;self.title=title
        self.marker='Pereprava managed v1 '+hashlib.sha256(f'{sid}:{cid}:{kind}'.encode()).hexdigest()[:24]
        # Marker in first row; only an exactly matching owned tab may be written.
        self.header=list(header)
        self.prefetched=None;known=binding(store,finance_cid,sid,cid,kind);prop=None
        if known is not None and hasattr(client,'grid_read'):
            try:
                direct=client.grid_read(sid,known,None if prefetch else [{'startRowIndex':0,'endRowIndex':1,'startColumnIndex':0,'endColumnIndex':2}])
            except gs.GoogleError as exc:
                if exc.status!=400 and exc.reason!='GRID_TOO_LARGE':raise
                direct=None
            if direct is not None:
                value=grid_cell(direct,0,0)
                if value=='Pereprava archived '+self.marker.split()[-1]:direct=None
                elif value!=self.marker:raise gs.GoogleError('Маркер привязанной вкладки изменён. Запись остановлена.')
                if direct is not None:
                    prop=direct['properties']
                    if prefetch:self.prefetched=direct
        if prop is None:
            meta=client.call(sid,'?fields=sheets.properties(sheetId,title,gridProperties(rowCount,columnCount))')
            props=[x['properties'] for x in meta.get('sheets',[])]
            prop=resolve_owned(client,sid,cid,kind,title,legacy_title,props,known)
        if prop:
            self.gid=prop['sheetId'];self.rows=prop['gridProperties']['rowCount'];self.cols=prop['gridProperties']['columnCount']
            if prop['title']!=title:
                client.call(sid,':batchUpdate',{'requests':[{'updateSheetProperties':{'properties':{'sheetId':self.gid,'title':title},'fields':'title'}}]})
        else:
            self.gid=secrets.randbelow(2_000_000_000)+1;self.rows=100;self.cols=max(22 if kind=='all' else 12,len(self.header))
            requests=[{'addSheet':{'properties':{'sheetId':self.gid,'title':title,'gridProperties':{'rowCount':self.rows,'columnCount':self.cols,'frozenRowCount':2}}}},cells(self.gid,1,0,[self.marker]),cells(self.gid,2,0,header),{'repeatCell':{'range':{'sheetId':self.gid,'startRowIndex':1,'endRowIndex':2,'startColumnIndex':0,'endColumnIndex':len(header)},'cell':{'userEnteredFormat':{'backgroundColor':{'red':.12,'green':.24,'blue':.38},'textFormat':{'bold':True,'foregroundColor':{'red':1,'green':1,'blue':1}},'wrapStrategy':'WRAP'}},'fields':'userEnteredFormat'}}]
            if kind=='all':
                # Trusted formulas only; user content always stringValue. Cloud recalculates totals.
                formulas=[(9,"=QUERY(B3:C,\"select B,sum(C) where B is not null group by B label B 'Валюта',sum(C) 'Остаток'\",0)"),(12,"=QUERY(B3:C,\"select B,sum(C) where C > 0 group by B label B 'Валюта',sum(C) 'Приход'\",0)"),(15,"=QUERY(B3:C,\"select B,sum(C) where C < 0 group by B label B 'Валюта',sum(C) 'Расход (со знаком)'\",0)"),(18,"=QUERY(B3:E,\"select B,E,sum(C) where C < 0 group by B,E label B 'Валюта',E 'Статья',sum(C) 'Расход'\",0)")]
                for index,formula in formulas:
                    requests.append({'updateCells':{'start':{'sheetId':self.gid,'rowIndex':1,'columnIndex':index},'rows':[{'values':[{'userEnteredValue':{'formulaValue':formula}}]}],'fields':'userEnteredValue'}})
            requests.append({'updateDimensionProperties':{'range':{'sheetId':self.gid,'dimension':'ROWS','startIndex':0,'endIndex':1},'properties':{'hiddenByUser':True},'fields':'hiddenByUser'}})
            client.call(sid,':batchUpdate',{'requests':requests})
        bind(store,finance_cid,sid,cid,kind,self.gid)
    def read(self,range_):
        path="'"+self.title.replace("'","''")+"'!"+range_
        return self.client.call(self.sid,'/values/'+urllib.parse.quote(path,safe='')+'?valueRenderOption=UNFORMATTED_VALUE').get('values',[])
    def verify_marker(self):
        if hasattr(self.client,'grid_read'):
            direct=self.client.grid_read(self.sid,self.gid,[{'startRowIndex':0,'endRowIndex':1,'startColumnIndex':0,'endColumnIndex':1}])
            if direct is None or grid_cell(direct,0,0)!=self.marker:raise gs.GoogleError('Маркер вкладки изменился. Запись остановлена.')
        elif self.read('A1:A1')!=[[self.marker]]:raise gs.GoogleError('Маркер вкладки изменился. Запись остановлена.')
    def write(self,req,maxrow=2,maxcol=8,verified=False):
        if not req:return
        if not verified:self.verify_marker()
        growth=[];rows=self.rows;cols=self.cols
        if maxrow>rows:
            rows=max(maxrow,rows+100);growth.append({'appendDimension':{'sheetId':self.gid,'dimension':'ROWS','length':rows-self.rows}})
        if maxcol>cols:
            cols=maxcol;growth.append({'appendDimension':{'sheetId':self.gid,'dimension':'COLUMNS','length':cols-self.cols}})
        self.client.call(self.sid,':batchUpdate',{'requests':growth+req});self.rows=rows;self.cols=cols
    def url(self):return f'https://docs.google.com/spreadsheets/d/{self.sid}/edit#gid={self.gid}'

class AllSheet:
    def __init__(self,client,sid,cid,scope=None,store=None):
        scope=scope or str(cid)
        self.sheet=ManagedSheet(client,sid,scope,gs.all_title(scope),'all',HEAD,legacy_title='Переправа · Вся база '+scope,store=store,finance_cid=cid)
        from render_memory import SpillIndex
        self.index=SpillIndex();self.next=3
        starts=list(range(3,self.sheet.rows+1,500))
        for offset in range(0,len(starts),4):
            group=starts[offset:offset+4];ranges=[f'A{start}:H{min(start+499,self.sheet.rows)}' for start in group]
            if hasattr(client,'batch_values'):
                prefix="'"+self.sheet.title.replace("'","''")+"'!";parts=client.batch_values(sid,[prefix+r for r in ranges])
            else:parts=[self.sheet.read(r) for r in ranges]
            for start,rows in zip(group,parts):
                for i,r in enumerate(rows,start):
                    r=normalized(r);uid=r[5]
                    if not uid:
                        if any(x!='' for x in r):raise gs.GoogleError('В постоянной вкладке есть строки без UID. Запись остановлена.')
                        continue
                    if uid in self.index:raise gs.GoogleError('Повтор UID в Google. Запись остановлена.')
                    self.index[uid]=(i,digest(r));self.next=max(self.next,i+1)
        self.initial=True
    def format_integer(self,guard):
        if self.sheet.read('B1:B1')==[['integer-v1']]:return
        guard();self.sheet.write([self.amount_format(2,self.sheet.rows,2,3),self.amount_format(2,self.sheet.rows,9,21),cells(self.sheet.gid,1,1,['integer-v1'])],maxcol=21)
    def amount_format(self,r0,r1,c0,c1):
        return {'repeatCell':{'range':{'sheetId':self.sheet.gid,'startRowIndex':r0,'endRowIndex':r1,'startColumnIndex':c0,'endColumnIndex':c1},'cell':{'userEnteredFormat':{'numberFormat':{'type':'NUMBER','pattern':'#,##0;-#,##0'}}},'fields':'userEnteredFormat.numberFormat'}}
    def update_rate(self,quote,guard):
        if not quote:return
        import usd_rate
        value=[usd_rate.label(quote),quote[0]]
        if getattr(self,'rate_written',None)==value:return
        guard()
        # V/W, outside A:H ledger and J:U summary queries.
        self.sheet.write([self.amount_format(1,2,22,23),cells(self.sheet.gid,2,21,value)],maxrow=2,maxcol=23)
        self.rate_written=value

    def apply(self,changes):
        req=[];updates={};nextrow=self.next; checks=[]
        for uid,row in changes.items():
            old=self.index.get(uid)
            if row is None:
                if not old:continue
                row=['','','','','',uid,'','Удалено']
            row=normalized(row);h=digest(row)
            if old and old[1]==h:continue
            r=old[0] if old else nextrow
            if not old:nextrow+=1
            if r<=self.sheet.rows:checks.append((r,uid if old else ''))
            req.append(self.amount_format(r-1,r,2,3))
            req.append(cells(self.sheet.gid,r,0,row,{2:str(row[3])}));updates[uid]=(r,h)
        if not req:return
        # Validate the exact affected UID cells, never scan the whole tab on a hot update.
        verified=False
        if hasattr(self.sheet.client,'grid_read'):
            ranges=[{'startRowIndex':0,'endRowIndex':1,'startColumnIndex':0,'endColumnIndex':1}]+[{'startRowIndex':r-1,'endRowIndex':r,'startColumnIndex':5,'endColumnIndex':6} for r,_ in checks]
            direct=self.sheet.client.grid_read(self.sheet.sid,self.sheet.gid,ranges)
            if direct is None or grid_cell(direct,0,0)!=self.sheet.marker:raise gs.GoogleError('Маркер вкладки изменился. Запись остановлена.')
            for r,expected in checks:
                if grid_cell(direct,r-1,5)!=expected:raise gs.GoogleError('Строки Google перемещены. Индекс будет перечитан.')
            verified=True
        else:
            if checks:
                q=[('valueRenderOption','UNFORMATTED_VALUE')]+[('ranges',"'"+self.sheet.title.replace("'","''")+f"'!F{r}:F{r}") for r,_ in checks]
                out=self.sheet.client.call(self.sheet.sid,'/values:batchGet?'+urllib.parse.urlencode(q)).get('valueRanges',[])
                if len(out)!=len(checks):raise gs.GoogleError('Google не подтвердил адреса строк.')
                for item,(_,expected) in zip(out,checks):
                    values=item.get('values',[]);actual=values[0][0] if values and values[0] else ''
                    if actual!=expected:raise gs.GoogleError('Строки Google перемещены. Индекс будет перечитан.')
        self.sheet.write(req,maxrow=nextrow-1,verified=verified);self.index.update(updates);self.next=nextrow
    def reconcile(self,store,cid,guard):
        # One initial paged reconciliation after restart/link change. Changes during
        # reconciliation remain in the coalesced dirty queue for subsequent passes.
        self.format_integer(guard)
        after=0
        with closing(store.connect(cid)) as db:upper=db.execute('SELECT COALESCE(MAX(id),0) FROM ledger').fetchone()[0]
        while True:
            with closing(store.connect(cid)) as db:rows=db.execute(SELECT+' WHERE l.id>? AND l.id<=? ORDER BY l.id LIMIT ?', (after,upper,BATCH)).fetchall()
            if not rows:break
            changes={r['uid']:record(r) for r in rows};guard();self.apply(changes);after=rows[-1]['id']
        # Recheck absence on SQLite before marking a remote UID deleted.
        from itertools import islice
        # Only existing remote identities, streamed in bounded pages. No full UID set.
        identities=iter(self.index)
        while True:
            keys=list(islice(identities,BATCH))
            if not keys:break
            with closing(store.connect(cid)) as db:rows=db.execute(SELECT+' WHERE l.uid IN ('+','.join('?' for _ in keys)+')',keys).fetchall()
            changes=dict.fromkeys(keys);changes.update({r['uid']:record(r) for r in rows});guard();self.apply(changes)
        self.initial=False
    def drain(self,store,cid,guard):
        with closing(store.connect(cid)) as db:
            db.execute('BEGIN'); dirty=db.execute('SELECT uid,version FROM google_live_dirty ORDER BY uid LIMIT ?', (BATCH,)).fetchall()
            if not dirty:return 0
            keys=[r[0] for r in dirty];rows=db.execute(SELECT+' WHERE l.uid IN ('+','.join('?' for _ in keys)+')',keys).fetchall();db.execute('COMMIT')
        changes=dict.fromkeys(keys);changes.update({r['uid']:record(r) for r in rows});guard();self.apply(changes)
        with closing(store.connect(cid)) as db:db.executemany('DELETE FROM google_live_dirty WHERE uid=? AND version=?',[(r[0],r[1]) for r in dirty])
        return len(dirty)

def sync_week(client,store,cid,sid,start,guard,cache,scope=None):
    from google_weekly import sync_week as weekly
    return weekly(client,store,cid,sid,start,guard,cache,scope)
