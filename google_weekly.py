"""Mode 2: one managed weekly operations sheet, with separate currency blocks.
SQLite is authoritative. Existing legacy weekly tabs are never modified.
Hidden column A holds stable row identities. Only changed rows/cells are written;
structural insert/delete shifts summaries and preserves manual input cells.
"""
from contextlib import closing
from datetime import date,timedelta
from difflib import SequenceMatcher
from functools import wraps
import hashlib
import urllib.parse
import google_sheets as gs
import usd_rate
from google_live import ManagedSheet,SELECT,col,pad,grid_rows,grid_cell

SUFFIX=' · Операции'
SEED='week-layout-v2'
MAX_WEEK_ROWS=5000
MAX_WEEK_COLS=200
MANUAL={'reserve','people','rate'}
FIXED={'section','header','opening','gapend','total','summarygap','expense','income','cash','reserve','working','food','people','rate','foodper','end'}

class Formula(str):pass

class StructureError(gs.GoogleError):pass

def snapshot(store,cid,start,end=None):
    end=end or (date.fromisoformat(start)+timedelta(days=6)).isoformat()
    with closing(store.connect(cid)) as db:
        db.execute('BEGIN')
        rows=db.execute(SELECT+' WHERE l.day_key BETWEEN ? AND ? ORDER BY l.day_key,l.id LIMIT ?', (start,end,MAX_WEEK_ROWS+1)).fetchall()
        if len(rows)>MAX_WEEK_ROWS:raise gs.GoogleError('Слишком много операций в периоде (максимум 5000). Выберите меньший период.')
        opening={r[0]:r[1]/100 for r in db.execute('SELECT currency,SUM(net_minor) FROM daily_totals WHERE day_key<? GROUP BY currency',(start,))}
        currencies={r[0] for r in db.execute('SELECT currency FROM finance_currencies')}
        cats={}
        for cc,name in db.execute('SELECT currency,name FROM categories ORDER BY currency,sort_order,id'):
            cats.setdefault(cc,[]).append(name)
        db.execute('COMMIT')
    currencies.update(('ARS','USD'));currencies.update(opening);currencies.update(r['currency'] for r in rows)
    return currencies,opening,cats,rows

def read_grid(sheet):
    if sheet.rows>MAX_WEEK_ROWS+2000:raise gs.GoogleError('Слишком много строк в недельной вкладке.')
    if sheet.cols>MAX_WEEK_COLS:raise gs.GoogleError('Слишком много столбцов в недельной вкладке.')
    out=[]
    # Formula rendering distinguishes trusted formulas from computed amounts.
    step=min(500,max(50,24000//sheet.cols))
    prefix="'"+sheet.title.replace("'","''")+"'!"
    pages=[(first,prefix+f'A{first}:{col(sheet.cols-1)}{min(first+step-1,sheet.rows)}') for first in range(2,sheet.rows+1,step)]
    if sheet.prefetched is not None:
        blocks=sheet.prefetched.get('data',[])
        if len(blocks)!=1 or blocks[0].get('startRow',0)!=0 or blocks[0].get('startColumn',0)!=0:raise gs.GoogleError('Google не подтвердил целостный диапазон вкладки.')
        out=grid_rows(blocks[0])[1:]
    else:
        for offset in range(0,len(pages),4):
            group=pages[offset:offset+4]
            if hasattr(sheet.client,'batch_values'):parts=sheet.client.batch_values(sheet.sid,[r for _,r in group],render='FORMULA')
            else:parts=[sheet.client.call(sheet.sid,'/values/'+urllib.parse.quote(r,safe='')+'?valueRenderOption=FORMULA').get('values',[]) for _,r in group]
            for (first,_),part in zip(group,parts):
                if part:
                    out.extend([[]]*max(0,first-2-len(out)));out.extend(part)
                if len(out)>MAX_WEEK_ROWS+1000:raise gs.GoogleError('Недельная вкладка слишком велика.')
    if out==[[SEED]]:return {},True
    old={}
    for row in out:
        key=row[0] if row else ''
        typ,sep,rest=str(key).partition(':')
        if not sep or not rest or typ not in FIXED|{'tx','gap'} or key in old:
            raise StructureError('Структура недельной вкладки изменена. Запись остановлена.')
        old[key]=row
    if not old:raise StructureError('Недельная вкладка не содержит служебных строк.')
    return old,False

def layout(currencies,opening,cats,records,old,days=7,reserves=None,quote=None,people=0,scale=False,first_row=2,compact_summary=False):
    reserves=reserves or {}
    # Keep historical currencies/columns even when their last transaction disappears.
    currencies=set(currencies)|{k.split(':',1)[1] for k in old if k.startswith('section:')}
    result={};headers={};bycur={}
    for r in records:bycur.setdefault(r['currency'],[]).append(r)
    for cc in sorted(currencies,key=lambda c:({'ARS':0,'USD':1}.get(c,2),c)):
        prev=old.get('header:'+cc)
        if prev and prev[1:4]!=['Дата','Описание','Приход']:raise StructureError('Заголовок недельной вкладки изменён.')
        names=list(prev[4:]) if prev else []
        if any(not isinstance(n,str) or not n for n in names) or len(names)!=len(set(names)):
            raise StructureError('Повтор или пустое имя статьи Google.')
        # Existing columns never move. Renamed/removed categories keep their old
        # column; current rows move to the new category column if required.
        for name in list(cats.get(cc,[]))+[(r['category'] or 'Без статьи') for r in bycur.get(cc,[]) if r['amount_minor']<0]:
            if name not in names:names.append(name)
        if len(names)+4>MAX_WEEK_COLS:raise gs.GoogleError('Слишком много статей в недельной вкладке.')
        headers[cc]=names
        def put(kind,*values):result[kind+':'+cc]=[kind+':'+cc,*values]
        put('section',cc+ (' · тыс.' if scale and cc=='ARS' else ''));put('header','Дата','Описание','Приход',*names)
        if not compact_summary:put('opening','','Остаток с прошлого раза',opening.get(cc,0))
        day=None
        for r in bycur.get(cc,[]):
            if day!=r['day_key']:
                day=r['day_key'];key=f'gap:{cc}:{day}';result[key]=[key]
            uid='tx:'+r['uid'];amount=r['amount_minor']/100
            vals=[uid,date.fromisoformat(day).strftime('%d.%m.%y'),r['note'],amount if amount>=0 else '']+['']*len(names)
            if amount<0:vals[4+names.index(r['category'] or 'Без статьи')]=-amount
            if uid in result:raise gs.GoogleError('Повтор UID в SQLite.')
            result[uid]=vals
        put('gapend');put('total','','Сумма по статьям');put('summarygap')
        if compact_summary:put('opening','','Остаток с прошлого раза',opening.get(cc,0))
        put('expense','','Расход');put('income','','Приход');put('cash','','Общий остаток на руках' if compact_summary else 'Остаток на руках')
        put('reserve','','Гомонковые');put('working','','Остаток в обороте')
        if cc=='ARS':
            put('food','','Продукты');put('people','','Количество людей');put('rate','','Курс ARS за USD');put('foodper','','Расход еды на человека в сутки (USD)')
        put('end')
    pos={k:i for i,k in enumerate(result,first_row)}
    for cc,names in headers.items():
        def p(kind):return pos[kind+':'+cc]
        def formula(kind,value):result[kind+':'+cc].append(Formula(value))
        a,b,t=(p('header') if compact_summary else p('opening'))+1,p('total')-1,p('total')
        if compact_summary:result['total:'+cc].append('')
        result['total:'+cc].extend(Formula(f'=SUM({col(j)}{a}:{col(j)}{b})') for j in range(4 if compact_summary else 3,4+len(names)))
        formula('expense',f'=SUM(E{t}:{col(3+len(names))}{t})' if names else '=0')
        formula('income',f'=SUM(D{a}:D{b})' if compact_summary else f'=D{t}')
        formula('cash',f'=D{p("opening")}+D{p("income")}-D{p("expense")}')
        if cc in reserves:
            result['reserve:'+cc][2]='Гомонковые · цель (бот)'
            result['reserve:'+cc].append(reserves[cc]/100)
        formula('working',f'=D{p("cash")}-D{p("reserve")}')
        if cc=='ARS':
            if people:
                result['people:ARS'][2]='Количество людей · бот';result['people:ARS'].append(people)
            elif len(old.get('people:ARS',[]))<4 or old['people:ARS'][3]=='':
                result['people:ARS'].append(1)
            if quote:
                result['rate:ARS'][2]=usd_rate.label(quote)
                result['rate:ARS'].append(quote[0])
            elif len(old.get('rate:ARS',[]))>2:
                result['rate:ARS'][2]=old['rate:ARS'][2]
            food=[f'{col(i+4)}{t}' for i,n in enumerate(names) if n.casefold()=='продукты']
            formula('food','='+'+'.join(food) if food else '=0')
            formula('foodper',f'=IFERROR(D{p("food")}/({days}*D{p("people")}*D{p("rate")}))')
    return result,headers

def color(name):
    h=hashlib.sha256(name.encode()).digest()
    return {k:.76+h[i]/255*.19 for i,k in enumerate(('red','green','blue'))}

WHITE={'red':1,'green':1,'blue':1}
MONEY={'type':'NUMBER','pattern':'#,##0;[Red]-#,##0'}
FOOD_DECIMAL={'type':'NUMBER','pattern':'#,##0.00;[Red]-#,##0.00'}
THOUSANDS={'type':'NUMBER','pattern':'#,##0,;[Red]-#,##0,'}
ORANGE={'red':1,'green':.68,'blue':.30}

def formatting(gid,r0,r1,c0,c1,style):
    return {'repeatCell':{'range':{'sheetId':gid,'startRowIndex':r0,'endRowIndex':r1,'startColumnIndex':c0,'endColumnIndex':c1},'cell':{'userEnteredFormat':style},'fields':','.join('userEnteredFormat.'+k for k in style)}}

def patch_cell(gid,r,c,v,note=None,fmt=None):
    value={'userEnteredValue':{'formulaValue':str(v)}} if isinstance(v,Formula) else gs._cell(v)
    if v=='':value={}
    if note is not None:value['note']=note
    fields='userEnteredValue'+(',note' if note is not None else '')
    if fmt is not None:value['userEnteredFormat']=fmt;fields+=',userEnteredFormat'
    return {'updateCells':{'start':{'sheetId':gid,'rowIndex':r-1,'columnIndex':c},'rows':[{'values':[value]}],'fields':fields}}

def dimension(gid,op,start,end):
    d={'range':{'sheetId':gid,'dimension':'ROWS','startIndex':start,'endIndex':end}}
    if op=='insertDimension':d['inheritFromBefore']=True
    return {op:d}

def properties(gid,dim,a,b,props):
    return {'updateDimensionProperties':{'range':{'sheetId':gid,'dimension':dim,'startIndex':a,'endIndex':b},'properties':props,'fields':','.join(props)}}

def row_diff(before,after):
    # Fixed summary/header/manual rows are anchors, even for large transfers
    # between currencies. Diff only transaction/day ranges between anchors.
    common=set(before)&set(after)
    anchors=[k for k in before if k.split(':',1)[0] in FIXED and k in common]
    if anchors!=[k for k in after if k.split(':',1)[0] in FIXED and k in common]:
        raise StructureError('Порядок служебных строк изменён.')
    oldpos={k:i for i,k in enumerate(before)};newpos={k:i for i,k in enumerate(after)}
    ops=[];a=c=0
    for k in anchors+[None]:
        b=oldpos[k] if k is not None else len(before);d=newpos[k] if k is not None else len(after)
        ops.extend((tag,a+i,a+j,c+x,c+y) for tag,i,j,x,y in SequenceMatcher(None,before[a:b],after[c:d],autojunk=False).get_opcodes())
        if k is not None:ops.append(('equal',b,b+1,d,d+1))
        a=b+1;c=d+1
    return ops

def sync_week(client,store,cid,sid,start,guard,cache,scope=None):
    if gs.period('thu',start)[0]!=start:raise gs.GoogleError('Неделя должна начинаться в четверг.')
    return sync_period(client,store,cid,sid,start,(date.fromisoformat(start)+timedelta(days=6)).isoformat(),guard,scope,weekly=True)

ACTIVE_TABS={}

def tab_admission(fn):
    @wraps(fn)
    def run(client,store,cid,sid,start,end,guard,scope=None,weekly=False,all_data=False):
        title,_,_=gs.operations_titles(scope or str(cid),start,end,weekly,all_data)
        key=(sid,title);token=object()
        if ACTIVE_TABS.setdefault(key,token) is not token:raise gs.GoogleError('Эта вкладка Google уже обновляется.',transient=True)
        context=gs.API_CONTEXT.set('mode=2')
        try:return fn(client,store,cid,sid,start,end,guard,scope,weekly,all_data)
        finally:gs.API_CONTEXT.reset(context);ACTIVE_TABS.pop(key,None)
    return run

@tab_admission
def sync_period(client,store,cid,sid,start,end,guard,scope=None,weekly=False,all_data=False):
    days=(date.fromisoformat(end)-date.fromisoformat(start)).days+1
    if days<1:raise gs.GoogleError('Начало периода позже конца.')
    data=snapshot(store,cid,start,end);guard();scope=scope or str(cid)
    title,legacy_title,kind=gs.operations_titles(scope,start,end,weekly,all_data)
    sheet=ManagedSheet(client,sid,scope,title,kind,[SEED],legacy_title=legacy_title,store=store,finance_cid=cid,prefetch=True)
    old,initial=read_grid(sheet)
    reserves=store.reserve_config(cid);quote=usd_rate.cached()
    thousands,people=store.google_display(cid);scale=thousands
    format_marker='display-v6:ars:'+str(int(scale))
    previous_format=[[grid_cell(sheet.prefetched,0,1)]] if sheet.prefetched is not None else sheet.read('B1:B1')
    reformat=previous_format!=[[format_marker]]
    old_format=previous_format not in ([["display-v6:ars:0"]],[["display-v6:ars:1"]])
    from google_technical import manual_cells
    managed={'reserve:'+cc for cc in reserves}|({'rate:ARS'} if quote else set())|({'people:ARS'} if people else set())
    saved=manual_cells(store,cid,sid,legacy_title,old,managed)
    desired,headers=layout(*data,old,days=days,reserves=reserves,quote=quote,people=people,scale=scale)
    for key,value in saved.items():
        if key in desired and key not in old and key not in managed:desired[key]=desired[key][:3]+[value]
    before=list(old);after=list(desired);kept=set();req=[]
    width=max(4,max(len(v) for v in desired.values()))
    growth=0;virtual_rows=sheet.rows
    if initial:
        req.extend([properties(sheet.gid,'COLUMNS',0,1,{'hiddenByUser':True}),properties(sheet.gid,'COLUMNS',1,2,{'pixelSize':96}),properties(sheet.gid,'COLUMNS',2,3,{'pixelSize':390}),properties(sheet.gid,'COLUMNS',3,width,{'pixelSize':112})])
    else:
        # Transform row identities without rewriting unchanged transactions. The
        # first visible row is the fixed ARS section, never delete the frozen row.
        if not before or before[0]!='section:ARS':raise StructureError('Первый валютный блок изменён.')
        ops=row_diff(before,after)
        for op,a,b,c,d in reversed(ops):
            if op=='equal':kept.update(before[a:b]);continue
            if a==0:raise StructureError('Структура валютных блоков изменена.')
            if b>a:
                req.append(dimension(sheet.gid,'deleteDimension',a+1,b+1));virtual_rows-=b-a
            if d>c and b<len(before):
                need=max(0,a+1+d-c-virtual_rows);growth+=need;virtual_rows+=need
                req.append(dimension(sheet.gid,'insertDimension',a+1,a+1+d-c));virtual_rows+=d-c
    if not initial and width>sheet.cols:
        req.append(properties(sheet.gid,'COLUMNS',sheet.cols,width,{'pixelSize':112}))
    structural=initial or before!=after
    managed_keys=managed
    for row,(key,vals) in enumerate(desired.items(),2):
        typ=key.split(':',1)[0];existing=key in kept;prev=old.get(key,[]) if existing else []
        if initial and row==2:prev=[SEED]
        # For manual cells only write the label/key, never value or formatting
        # on existing rows. Row insertions keep them by identity.
        managed=key in managed_keys
        if typ in MANUAL and not existing and key in old:
            raise StructureError('Ручная строка перемещена. Запись остановлена.')
        n=max(len(vals),len(prev)) if typ not in MANUAL else len(vals)
        vv=pad(vals,n);pp=pad(prev,n)
        # Currency block is tracked without looking up every operation.
        if typ=='section':current=key.split(':',1)[1]
        money=THOUSANDS if scale and current=='ARS' else MONEY
        names=headers[current]
        if typ=='tx' and not existing:
            req.append(formatting(sheet.gid,row-1,row,1,4+len(names),{'backgroundColor':WHITE}))
        for j,(v,p) in enumerate(zip(vv,pp)):
            formula=isinstance(v,Formula)
            if existing and v==p and not (structural and formula):continue
            if not existing and v=='' and p=='':continue
            fmt=None;note=None
            if typ=='header' and j>=1:
                fmt={'backgroundColor':color(names[j-4]) if j>=4 else {'red':.84,'green':.90,'blue':.95},'textFormat':{'bold':True},'wrapStrategy':'WRAP'}
            elif typ=='tx' and j>=3:
                note=str(vals[2]) if v!='' else ''
                # Preserve formatting on unchanged cells. Move/clear the old
                # category fill only when an amount cell actually changes.
                fmt={'backgroundColor':color(names[j-4]) if j>=4 and j-4<len(names) and v!='' else WHITE,'numberFormat':money}
            elif typ=='tx' and j==2 and not existing:
                fmt={'wrapStrategy':'WRAP'}
            elif typ in {'total','cash','working','section'} and not existing and j>=1:
                fmt={'textFormat':{'bold':True},**({'numberFormat':money} if j>=3 else {})}
            elif j>=3 and not existing:fmt={'numberFormat':MONEY if typ in ('people','rate','foodper') else money}
            req.append(patch_cell(sheet.gid,row,j,v,note,fmt))
        if typ in MANUAL and not existing and not managed:
            req.append(patch_cell(sheet.gid,row,3,vals[3] if len(vals)>3 else '',fmt={'numberFormat':MONEY if typ in ('people','rate') else money,'backgroundColor':{'red':1,'green':.95,'blue':.78}}))
        if typ=='tx' and existing and len(prev)>2 and prev[2]!=vals[2]:
            # Description-only edit must also refresh the native amount note.
            for j,v in enumerate(vals[3:],3):
                if v!='' and j<len(prev) and prev[j]==v:req.append(patch_cell(sheet.gid,row,j,v,str(vals[2])))
    if reformat or structural or width>sheet.cols:
        req.append(properties(sheet.gid,'ROWS',1,len(after)+1,{'pixelSize':24}))
        req.append(formatting(sheet.gid,1,len(after)+1,2,3,{'wrapStrategy':'CLIP'}))
        # Only format fields, never overwrite values/formulas or manual fills.
        all_blocks=structural or width>sheet.cols or old_format
        for row,key in enumerate(after,2):
            typ=key.split(':',1)[0]
            if typ=='section':
                current=key.split(':',1)[1]
                if all_blocks or current=='ARS':
                    end_row=after.index('end:'+current)+2
                    req.append(formatting(sheet.gid,row-1,end_row,3,4+len(headers[current]),{'numberFormat':THOUSANDS if scale and current=='ARS' else MONEY}))
            if not all_blocks and current!='ARS':continue
            if typ in ('people','rate','foodper'):
                req.append(formatting(sheet.gid,row-1,row,3,4,{'numberFormat':FOOD_DECIMAL if typ=='foodper' else MONEY}))
            if typ=='gap':
                own_width=4+len(headers[current])
                req.append(formatting(sheet.gid,row-1,row,1,own_width,{'backgroundColor':ORANGE}))
                # Clear the legacy cross-currency tail, and any inherited fill
                # on a newly inserted separator. Never touch values/formulas
                # or cells beyond the managed register's maximum width.
                if own_width<width:req.append(formatting(sheet.gid,row-1,row,own_width,width,{'backgroundColor':WHITE}))
        if reformat:req.append(patch_cell(sheet.gid,1,1,format_marker))
    # All structural operations and data updates commit in one Sheets batch;
    # ambiguous network results are reconciled by rereading identities next pass.
    if req:
        guard()
        # The first marker check inside write protects against accidental writes
        # into an unrelated tab. The managed tab is single-writer (no manual sorting).
        sheet.write(req,maxrow=sheet.rows+growth+max(0,len(after)+1-virtual_rows),maxcol=width)
    return [sheet.url()]



def repair_week(client,store,cid,sid,start,guard,scope):
    """Explicit recovery only. Archive the owned damaged tab; never delete it."""
    import secrets
    from google_live import cells,bind,binding,resolve_owned
    try:return sync_week(client,store,cid,sid,start,guard,{},scope)
    except StructureError:pass
    end=gs.period('thu',start)[1];title,legacy,kind=gs.operations_titles(scope,start,end,True,False)
    key=(sid,title);token=object()
    if ACTIVE_TABS.setdefault(key,token) is not token:raise gs.GoogleError('Эта вкладка Google уже обновляется.',transient=True)
    try:
        gid=binding(store,cid,sid,scope,kind)
        if gid is None:raise gs.GoogleError('Нет подтверждённой привязки для восстановления.')
        props=[x['properties'] for x in client.call(sid,'?fields=sheets.properties(sheetId,title,gridProperties(rowCount,columnCount))').get('sheets',[])]
        prop=resolve_owned(client,sid,scope,kind,title,legacy,props,gid)
        if prop is None or prop['sheetId']!=gid:raise gs.GoogleError('Привязка изменилась. Повторите проверку.')
        marker='Pereprava managed v1 '+hashlib.sha256(f'{sid}:{scope}:{kind}'.encode()).hexdigest()[:24]
        new=secrets.randbelow(2_000_000_000)+1;archive=(title[:64]+' · Архив '+str(gid)+' '+secrets.token_hex(3))[:100]
        guard()
        req=[{'updateSheetProperties':{'properties':{'sheetId':gid,'title':archive},'fields':'title'}},
             cells(gid,1,0,['Pereprava archived '+marker.split()[-1]]),
             {'addSheet':{'properties':{'sheetId':new,'title':title,'gridProperties':{'rowCount':100,'columnCount':12,'frozenRowCount':2}}}},
             cells(new,1,0,[marker]),cells(new,2,0,[SEED]),properties(new,'ROWS',0,1,{'hiddenByUser':True})]
        reply=client.call(sid,':batchUpdate',{'requests':req})
        if len(reply.get('replies',[]))!=len(req):raise gs.GoogleError('Google не подтвердил восстановление.',ambiguous=True)
        bind(store,cid,sid,scope,kind,new)
        gs.LOG.info('GOOGLE repair week=%s old_gid=%s new_gid=%s original_preserved=1',start,gid,new)
    finally:ACTIVE_TABS.pop(key,None)
    return sync_week(client,store,cid,sid,start,guard,{},scope)
