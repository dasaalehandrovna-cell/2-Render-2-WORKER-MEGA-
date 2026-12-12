"""Independent Google finance report exporter. Local SQL is the only ledger.
No Sheets readback is imported; no network calls in ordinary finance handlers.
"""
import base64
from contextlib import closing
from datetime import date, timedelta, datetime
import calendar
import json
import os
import re
import secrets
import subprocess
import tempfile
import time
import urllib.parse
import urllib.request
import urllib.error
import http.client
import logging
from collections import deque
from contextvars import ContextVar
from math import ceil

LOG=logging.getLogger("finance23")
API_CONTEXT=ContextVar("google_api_context",default="mode=manual/tech")
LATENCY={}
QUOTA_UNTIL=0.0

API='https://sheets.googleapis.com/v4/spreadsheets/'
TOKEN='https://oauth2.googleapis.com/token'
SCOPE='https://www.googleapis.com/auth/spreadsheets'
ID_RE=re.compile(r'[A-Za-z0-9_-]{20,150}')
MAX_ROWS=12000
MAX_BYTES=2_000_000

class GoogleError(RuntimeError):
    def __init__(self,message,*,status=None,operation=None,ambiguous=False,transient=False,reason=None):
        super().__init__(message);self.status=status;self.operation=operation;self.ambiguous=ambiguous;self.transient=transient;self.reason=reason

def diagnostic(exc):
    if not isinstance(exc,GoogleError):return type(exc).__name__
    return f'{exc} [HTTP={exc.status or "-"}; op={exc.operation or "local"}; reason={exc.reason or "-"}; unknown_write={int(exc.ambiguous)}]'

def retry_delay(exc,failures):
    if isinstance(exc,GoogleError) and (exc.status in (401,403,404,429) or not exc.transient):return min(600,60*2**min(max(0,failures-1),4))
    return min(60,2**min(max(0,failures),6))

def record_latency(key,ms):
    samples=LATENCY.setdefault(key,deque(maxlen=128));samples.append(float(ms))

def latency_stats():
    result={}
    for key,samples in list(LATENCY.items()):
        values=sorted(samples.copy());n=len(values)
        if n:result[key]={'samples':n,'avg_ms':round(sum(values)/n,1),'p95_ms':round(values[ceil(.95*n)-1],1),'max_ms':round(values[-1],1)}
    return result

def sheet_id(raw):
    raw=str(raw or '').strip()
    if ID_RE.fullmatch(raw):return raw
    url=urllib.parse.urlsplit(raw)
    if url.scheme!='https' or url.netloc!='docs.google.com':raise GoogleError('Нужна ссылка https://docs.google.com/spreadsheets/d/…/edit')
    m=re.fullmatch(r'/spreadsheets/d/([A-Za-z0-9_-]{20,150})(?:/edit|/view|/copy)?/?',url.path)
    if not m:raise GoogleError('Некорректная ссылка Google Sheets')
    return m.group(1)

MINI_APP_SPREADSHEET_ID='13hRvyefcthckpTAKg_TQ208OEEcW18HQJOOmGR9B80Y'

def owner_target(mode=1):
    # Both owner report modes use their own distinct tabs in the Mini workbook.
    return MINI_APP_SPREADSHEET_ID

def credentials():
    try:
        data=json.loads(os.getenv('GOOGLE_SERVICE_ACCOUNT_JSON',''))
        if data.get('type')!='service_account' or not re.fullmatch(r'[^\s@]+@[^\s@]+',data['client_email']):raise ValueError()
        if not data['private_key'].startswith('-----BEGIN PRIVATE KEY-----'):raise ValueError()
        return data
    except (ValueError,TypeError,KeyError,AttributeError):raise GoogleError('В Render не настроен GOOGLE_SERVICE_ACCOUNT_JSON') from None

def service_email():
    try:return credentials()['client_email']
    except GoogleError:return ''

def _b64(value):return base64.urlsafe_b64encode(value).rstrip(b'=').decode('ascii')

class Transport:
    """One HTTPS connection per Google host and client; idle reconnect, no write replay."""
    def __init__(self):self.connections={};self.last_used={};self.timing={}
    def close(self):
        for conn in self.connections.values():conn.close()
        self.connections.clear();self.last_used.clear()
    def __del__(self):self.close()
    def request(self,url,data,headers,timeout):
        u=urllib.parse.urlsplit(url)
        if u.scheme!='https' or u.hostname not in ('sheets.googleapis.com','oauth2.googleapis.com'):raise ValueError('unexpected Google host')
        host=u.hostname;conn=self.connections.get(host)
        if conn is not None and time.monotonic()-self.last_used.get(host,0)>30:
            conn.close();self.connections.pop(host,None);conn=None
        if conn is None:conn=self.connections[host]=http.client.HTTPSConnection(host,timeout=timeout)
        self.timing={'reused':int(conn.sock is not None)}
        try:
            conn.request('POST' if data is not None else 'GET',u.path+('?' + u.query if u.query else ''),body=data,headers=headers or {})
            response=conn.getresponse();limit=2_000_000 if ':getByDataFilter' in u.path and response.status<400 else 16_000_000
            raw=response.read(limit+1);self.last_used[host]=time.monotonic()
            if len(raw)>limit:
                if ':getByDataFilter' in u.path:raise GoogleError('Большая вкладка: требуется постраничное чтение.',reason='GRID_TOO_LARGE')
                raise ValueError('oversized response')
            return response.status,raw
        except Exception:
            conn.close();self.connections.pop(host,None);self.last_used.pop(host,None);raise


def _request(url, data=None, headers=None, timeout=18, *, transport=None):
    global QUOTA_UNTIL
    op='oauth' if url==TOKEN else 'gridRead' if ':getByDataFilter' in url else 'batchUpdate' if data is not None else 'batchGet' if '/values:batchGet?' in url else 'values' if '/values/' in url else 'metadata'
    write=op=='batchUpdate';start=time.monotonic();status=None
    if op!='oauth' and time.monotonic()<QUOTA_UNTIL:raise GoogleError('Пауза после лимита Google Sheets API.',status=429,operation=op,transient=True,reason='LOCAL_COOLDOWN')
    try:
        for attempt in range(2):
            try:
                if transport is None: # Compatibility for standalone callers.
                    with urllib.request.urlopen(urllib.request.Request(url,data=data,headers=headers or {}),timeout=timeout) as response:
                        status=getattr(response,'status',200);return json.load(response)
                status,raw=transport.request(url,data,headers,timeout)
                if status<400:return json.loads(raw)
            except urllib.error.HTTPError as exc:status=exc.code
            except GoogleError:raise
            except (OSError,http.client.HTTPException,ValueError):
                if attempt or write or op=='oauth':raise GoogleError('Google API: сеть или неверный ответ. Повторите позже.',status=status,operation=op,ambiguous=write,transient=True) from None
                continue
            if status==429:QUOTA_UNTIL=max(QUOTA_UNTIL,time.monotonic()+60)
            msg='Google отклонил доступ. Проверьте ссылку, права «Редактор» и Google Sheets API.' if status in (401,403,404) else 'Лимит Google Sheets API. Повторите позже.' if status==429 else 'Google API: HTTP '+str(status)
            raise GoogleError(msg,status=status,operation=op,ambiguous=write and status>=500,transient=status==429 or status>=500)
    finally:
        elapsed=(time.monotonic()-start)*1000
        record_latency(API_CONTEXT.get().split()[0]+':'+op,elapsed)
        from mini_diag import sample
        sample('google',elapsed)
        LOG.info('GOOGLE API %s op=%s status=%s ms=%.1f',API_CONTEXT.get(),op,status or 'network',elapsed)

class Client:
    def __init__(self):self.token=None;self.token_until=0;self.transport=Transport()
    def authorize(self):
        c=credentials(); now=int(time.time())
        claims={'iss':c['client_email'],'scope':SCOPE,'aud':TOKEN,'iat':now,'exp':now+3600}
        unsigned=(_b64(b'{"alg":"RS256","typ":"JWT"}')+'.'+_b64(json.dumps(claims,separators=(',',':')).encode())).encode('ascii')
        try:
            with tempfile.TemporaryDirectory(prefix='sheets_auth_') as tmp:
                key=os.path.join(tmp,'key.pem'); fd=os.open(key,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
                with os.fdopen(fd,'w') as f:f.write(c['private_key'])
                sig=subprocess.run(['openssl','dgst','-sha256','-sign',key],input=unsigned,capture_output=True,check=True,timeout=5).stdout
        except (OSError,subprocess.SubprocessError):raise GoogleError('Не удалось подписать ключ сервисного аккаунта') from None
        out=_request(TOKEN,urllib.parse.urlencode({'grant_type':'urn:ietf:params:oauth:grant-type:jwt-bearer','assertion':unsigned.decode()+'.'+_b64(sig)}).encode(),{'Content-Type':'application/x-www-form-urlencoded'},transport=self.transport)
        self.token=out.get('access_token')
        self.token_until=time.monotonic()+max(1,int(out.get('expires_in',3600))-60)
        if not self.token:raise GoogleError('Google не выдал токен')
    def call(self,sid,suffix='',body=None):
        if not ID_RE.fullmatch(sid):raise GoogleError('Некорректный ID таблицы')
        if not self.token or (self.token_until and time.monotonic()>=self.token_until):self.authorize()
        data=None if body is None else json.dumps(body,ensure_ascii=False,separators=(',',':')).encode()
        if data and len(data)>MAX_BYTES:raise GoogleError('Отчёт слишком большой. Выберите меньший период.')
        try:return _request(API+sid+suffix,data,{'Authorization':'Bearer '+self.token,'Content-Type':'application/json'},transport=self.transport)
        except GoogleError as exc:
            if exc.status==401:self.token=None;self.token_until=0
            raise
    def batch_values(self,sid,ranges,render='UNFORMATTED_VALUE'):
        params=[('valueRenderOption',render)]+[('ranges',r) for r in ranges]
        data=self.call(sid,'/values:batchGet?'+urllib.parse.urlencode(params)).get('valueRanges',[])
        if len(data)!=len(ranges):raise GoogleError('Google не подтвердил все диапазоны.',operation='batchGet',transient=True)
        return [item.get('values',[]) for item in data]
    def grid_read(self,sid,gid,ranges=None):
        filters=[{'gridRange':{'sheetId':int(gid),**r}} for r in (ranges or [{}])]
        fields='sheets(properties(sheetId,title,gridProperties(rowCount,columnCount)),data(startRow,startColumn,rowData(values(userEnteredValue))))'
        out=self.call(sid,':getByDataFilter?fields='+urllib.parse.quote(fields,safe=''),{'dataFilters':filters})
        matches=[s for s in out.get('sheets',[]) if s.get('properties',{}).get('sheetId')==gid]
        return matches[0] if len(matches)==1 else None
    def metadata(self,sid):
        return self.call(sid,'?fields=sheets.properties(sheetId,title)')
    def verify(self,sid,challenge=None):
        meta=self.metadata(sid)
        sheets=[s.get('properties',{}) for s in meta.get('sheets',[])]
        if challenge:
            matches=[s for s in sheets if s.get('title')==challenge]
            if len(matches)!=1:raise GoogleError('Не найден лист с вашим кодом. Переименуйте пустую вкладку по инструкции.')
            # Only the fresh, user-created proof sheet is touched. No existing data is read.
            target=matches[0]['sheetId']
            self.call(sid,':batchUpdate',{'requests':[{'updateCells':{'start':{'sheetId':target,'rowIndex':0,'columnIndex':0},'rows':[{'values':[{'note':'Переправа: доступ редактора подтверждён.'}]}],'fields':'note'}}]})
        else:
            # Owner verification: atomic add/remove of a brand-new temporary sheet.
            target=secrets.randbelow(2_000_000_000)+1
            self.call(sid,':batchUpdate',{'requests':[{'addSheet':{'properties':{'sheetId':target,'title':'Pereprava check '+secrets.token_hex(6),'gridProperties':{'rowCount':1,'columnCount':1}}}},{'deleteSheet':{'sheetId':target}}]})
    def publish(self,sid,title,rows):
        gid=secrets.randbelow(2_000_000_000)+1
        title=(re.sub(r'[\\/?*\[\]:]',' ',title)[:90]+' '+secrets.token_hex(4))[:100]
        body=report_requests(gid,title,rows)
        reply=self.call(sid,':batchUpdate',body)
        actual=((reply.get('replies') or [{}])[0].get('addSheet') or {}).get('properties',{}).get('sheetId')
        if actual!=gid:raise GoogleError('Google не подтвердил создание вкладки')
        return f'https://docs.google.com/spreadsheets/d/{sid}/edit#gid={gid}'

def period(kind,day):
    d=date.fromisoformat(day)
    if kind=='day':return day,day
    if kind in ('week','thu'):
        a=d-timedelta(days=(d.weekday()-(3 if kind=='thu' else 0))%7)
        return a.isoformat(),(a+timedelta(days=6)).isoformat()
    if kind=='month':return d.replace(day=1).isoformat(),d.replace(day=calendar.monthrange(d.year,d.month)[1]).isoformat()
    if kind=='all':return '0001-01-01','9999-12-31'
    raise GoogleError('Неизвестный период')

def period_title(start,end,kind=None):
    """Human-readable stable period label, independent of sheet IDs."""
    if kind=='all':return 'Все даты'
    a,b=date.fromisoformat(start),date.fromisoformat(end)
    def yy(d):return d.strftime('%y' if 2000<=d.year<2100 else '%Y')
    if a==b:return a.strftime('%d.%m.')+yy(a)+' (день)'
    if kind is None:
        if period('month',start)==(start,end):kind='month'
        elif period('week',start)==(start,end):kind='week'
        else:kind='custom'
    left=a.strftime('%d.%m')+('.'+yy(a) if a.year!=b.year else '')
    return left+'-'+b.strftime('%d.%m.')+yy(b)+' ('+{'thu':'чт-ср','week':'пн-вс','month':'месяц'}.get(kind,'период')+')'


def all_title(scope):return 'Вся база · '+scope


def operations_titles(scope,start,end,weekly=False,all_data=False):
    prefix='Переправа · '+scope+' · '
    suffix=' · Операции'
    if all_data:return 'Все даты · '+scope+suffix,prefix+'Все даты'+suffix,'period-operations-v2:all'
    kind='week-operations-v2:'+start if weekly else 'period-operations-v2:'+start+':'+end
    label=period_title(start,end,'thu' if weekly else None)
    return label+' · '+scope+suffix,prefix+start+('' if weekly else ' — '+end)+suffix,kind


def operations_identity(scope,title):
    """Parse only our exact old/new generated titles; markers are verified by callers."""
    prefix='Переправа · '+scope+' · ';suffix=' · Операции'
    if title.startswith(prefix) and title.endswith(suffix):
        label=title[len(prefix):-len(suffix)]
        if label=='Все даты':return 'period-operations-v2:all',title
        if re.fullmatch(r'\d{4}-\d{2}-\d{2}',label):return 'week-operations-v2:'+label,title
        if re.fullmatch(r'\d{4}-\d{2}-\d{2} — \d{4}-\d{2}-\d{2}',label):return 'period-operations-v2:'+label.replace(' — ',':'),title
        return None
    tail=' · '+scope+suffix
    if not title.endswith(tail):return None
    label=title[:-len(tail)]
    if label=='Все даты':
        _,old,kind=operations_titles(scope,'','',all_data=True)
        return kind,old
    m=re.fullmatch(r'(\d{2})\.(\d{2})(?:\.(\d{2}|\d{4}))?(?:-(\d{2})\.(\d{2})\.(\d{2}|\d{4}))? \((день|чт-ср|пн-вс|месяц|период)\)',label)
    if not m:return None
    d1,m1,y1,d2,m2,y2,kind=m.groups()
    def year(v):return int(v)+(2000 if len(v)==2 else 0)
    try:
        b=date(year(y2 or y1),int(m2 or m1),int(d2 or d1))
        a=date(year(y1 or y2),int(m1),int(d1))
        new,old,identity=operations_titles(scope,a.isoformat(),b.isoformat(),weekly=kind=='чт-ср')
        if new==title:return identity,old
    except (ValueError,TypeError):pass
    return None


def report_rows(store,cid,start,end):
    """Consistent read-only SQLite snapshot, released BEFORE any network call."""
    records=[]; category_totals={}; estimated_bytes=0
    with closing(store.connect(cid)) as db:
        db.execute('BEGIN')
        cur=db.execute('''SELECT l.day_key,l.currency,l.amount_minor,l.note,COALESCE(c.name,''),l.uid,l.ambiguous
              FROM ledger l LEFT JOIN categories c ON c.id=l.category_id
              WHERE l.day_key BETWEEN ? AND ? ORDER BY l.currency,l.day_key,l.id LIMIT ?''',(start,end,MAX_ROWS+1))
        for day,cc,amount,note,category,uid,ambiguous in cur:
            if len(records)>=MAX_ROWS:raise GoogleError('Более 12 000 операций. Выберите меньший период.')
            # Bound RAM before building the JSON. Descriptions are both text and native notes.
            estimated_bytes+=350+2*len(str(note).encode('utf-8'))+len(str(category).encode('utf-8'))+len(str(uid))
            if estimated_bytes>MAX_BYTES-160_000:raise GoogleError('Отчёт слишком большой. Выберите меньший период.')
            records.append(('record',[date.fromisoformat(day).strftime('%d.%m.%y'),cc,amount/100,note,category,uid,'Да' if ambiguous else '']))
            if amount<0:
                key=(cc,category or 'Без статьи');total,count=category_totals.get(key,(0,0))
                category_totals[key]=(total-amount,count+1)
        summaries=db.execute('''SELECT currency, SUM(CASE WHEN day_key<? THEN net_minor ELSE 0 END),
            SUM(CASE WHEN day_key BETWEEN ? AND ? THEN income_minor ELSE 0 END),
            SUM(CASE WHEN day_key BETWEEN ? AND ? THEN expense_minor ELSE 0 END)
            FROM daily_totals WHERE day_key<=? GROUP BY currency ORDER BY currency''',(start,start,end,start,end,end)).fetchall()
        db.execute('COMMIT')
    rows=[('header',['Валюта','Начало','Приход','Расход','Остаток','Период',''])]
    # Report summaries and data share the same SQL read transaction, no cross-currency math.
    for cc,opening,income,expense in summaries:
        rows.append(('summary',[cc,opening/100,income/100,expense/100,(opening+income-expense)/100, 'Все даты' if start=='0001-01-01' else start+' — '+end,'']))
    if category_totals:
        rows.append(('blank',[]))
        rows.append(('header',['Валюта','Статья расходов','Расход','Операций','','','']))
        for (cc,cat),(total,count) in sorted(category_totals.items()):
            rows.append(('category',[cc,cat,total/100,count,'','','']))
    import usd_rate
    quote=usd_rate.cached()
    if quote:rows.append(('rate',[usd_rate.label(quote),quote[0],'','','','','']))
    rows.append(('blank',[]))
    rows.append(('header',['Дата','Валюта','Сумма','Описание','Статья','ID операции','Неясное число']))
    rows.extend(records)
    return rows

def _cell(value):
    # Never allow untrusted descriptions to become formulas in Google Sheets.
    if isinstance(value,(int,float)):return {'userEnteredValue':{'numberValue':value}}
    return {'userEnteredValue':{'stringValue':str(value)}}

def report_requests(gid,title,rows):
    req=[{'addSheet':{'properties':{'sheetId':gid,'title':title,'gridProperties':{'rowCount':max(len(rows),1),'columnCount':7,'frozenRowCount':1}}}}]
    cells=[]
    for kind,values in rows:
        row=[_cell(x) for x in values]
        if kind=='record' and values[3]:row[2]['note']=str(values[3])
        cells.append({'values':row})
    req.append({'updateCells':{'start':{'sheetId':gid,'rowIndex':0,'columnIndex':0},'rows':cells,'fields':'userEnteredValue,note'}})
    def fmt(r0,r1,c0,c1,style):
        if r1>r0:req.append({'repeatCell':{'range':{'sheetId':gid,'startRowIndex':r0,'endRowIndex':r1,'startColumnIndex':c0,'endColumnIndex':c1},'cell':{'userEnteredFormat':style},'fields':'userEnteredFormat'}})
    num={'numberFormat':{'type':'NUMBER','pattern':'#,##0;-#,##0'}}
    for idx,(kind,values) in enumerate(rows):
        if kind=='header':fmt(idx,idx+1,0,7,{'backgroundColor':{'red':0.12,'green':0.24,'blue':0.38},'textFormat':{'bold':True,'foregroundColor':{'red':1,'green':1,'blue':1}},'wrapStrategy':'WRAP'})
        elif kind=='summary':fmt(idx,idx+1,1,5,num)
        elif kind=='category':fmt(idx,idx+1,2,3,num)
    first=next((i for i,(k,_) in enumerate(rows) if k=='record'),len(rows))
    fmt(first,len(rows),2,3,num)
    for col,width in enumerate((125,100,125,340,190,245,120)):
        req.append({'updateDimensionProperties':{'range':{'sheetId':gid,'dimension':'COLUMNS','startIndex':col,'endIndex':col+1},'properties':{'pixelSize':width},'fields':'pixelSize'}})
    if first<len(rows):req.append({'setBasicFilter':{'filter':{'range':{'sheetId':gid,'startRowIndex':first-1,'endRowIndex':len(rows),'startColumnIndex':0,'endColumnIndex':7}}}})
    return {'requests':req}
