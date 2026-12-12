"""Manual-only visual registers adapted from LOWER 2.7.70.20 for Mini App.
No ledger changes, no automatic report rewrites, and no Telegram UI dependency.
"""
from collections import defaultdict
from contextlib import closing
from datetime import date
import hashlib,secrets,urllib.parse
import google_sheets as gs
import google_weekly as weekly
import usd_rate

NAMES=('Цветной','Компактный','Рейтинг статей','Тепловая карта','Тёмный','По дням','Дашборд','Классика + диаграммы ARS/USD','Дашборд ARS/USD + таблица','Бухгалтерский регистр','Малый бизнес','Домашний бюджет','Стандартный компактный','Бытовой · по дням','Стандартный расширенный','Enterprise · промышленный','Банковский регистр','CFO · финансовый директор','Аудиторский регистр','Стандартный расширенный без диаграмм')
PALETTES=(('183B56','087F8C','E5F5F4','17324D','F2F7FB'),('244D45','16835B','E4F4E9','183C35','F4F8F5'),('473479','7553B6','EEE8FA','30234B','F7F3FC'),('803C16','D97706','FFF1D7','4A2C13','FFF9EF'),('172033','2563EB','293B58','F3F6FC','202C42'),('174A73','167DAA','E4F1FA','163B57','F1F7FC'),('123B45','087E8B','E1F5F4','15343C','F2F8F8'))
REGISTER_STYLES=tuple(range(10,21));EXTENDED_STYLES=(15,16,18,20)
REGISTER_THEMES={10:('263746','25313A','EEF1F3','ADB9C3','DCE5E8',10,10),11:('153C58','173B53','E8F1F7','A5C8DF','D9E8E1',12,11),12:('35665C','28443C','EDF6EF','C2DDC6','E5EFE8',12,12),13:('174A73','17324D','E5EDF5','FFAD4D','F2E6CE',10,11),14:('68503B','44372D','FAF2E7','E8C89F','F4EBDD',8,11),15:('174A73','17324D','E5EDF5','FFAD4D','F2E6CE',10,11),16:('20364D','20364D','E8EDF2','9BAEBD','E0EAE5',8,11),17:('303030','202020','EEEEEE','B0B0B0','E5E5E5',8,10),18:('193C55','17324D','E4EDF4','91B6CD','D9E9E2',8,11),19:('3C4855','28323D','EDF0F3','B2BDC7','E4E8EC',8,10),20:('174A73','17324D','E5EDF5','FFAD4D','F2E6CE',10,11)}
ACTIVE={}

def rgb(value):return {k:int(value[i:i+2],16)/255 for k,i in zip(('red','green','blue'),(0,2,4))}

def identity(scope,kind,a,b,style):
    if not 1<=style<=len(NAMES):raise ValueError('Invalid visual style')
    period='all' if kind=='all' else a+':'+b
    key=f'visual-v1:{period}:{style}'
    title=gs.period_title(a,b,'all' if kind=='all' else 'thu' if kind=='thu' and gs.period('thu',a)==(a,b) else None)+' · Тест '+str(style)+' · '+scope
    return key,title[:100]

def currencies_order(currencies):return sorted(currencies,key=lambda c:({'ARS':0,'USD':1}.get(c,2),c))

def build_rows(data,start,end,style,reserves,people,quote,scale):
    currencies,opening,cats,records=data
    rows=[('title',['','ПЕРЕПРАВА · '+NAMES[style-1],start+' — '+end]),('info',['','Тестовый снимок · только вручную'])]
    bycur=defaultdict(list)
    for r in records:bycur[r['currency']].append(r)
    for cc in currencies_order(currencies):
        entries=bycur[cc];totals={n:0 for n in cats.get(cc,[])};daily=defaultdict(lambda:defaultdict(int));income=0
        divisor=100000 if scale and cc=='ARS' else 100
        for r in entries:
            v=r['amount_minor'];name=r['category'] or 'Без статьи'
            if v<0:totals[name]=totals.get(name,0)-v;daily[r['day_key']][name]-=v
            else:income+=v;daily[r['day_key']][None]+=v
        expense=sum(totals.values());cash=round(opening.get(cc,0)*100)+income-expense;reserve=reserves.get(cc,0)
        money=lambda x:x/divisor
        rows.append(('section',['',cc+(' · тыс.' if divisor==100000 else '')]))
        summary=[('Остаток с прошлого раза',round(opening.get(cc,0)*100)),('Приход',income),('Расход',expense),('Остаток на руках',cash),('Гомонковые',reserve),('Остаток в обороте',cash-reserve)]
        if style in (2,7):summary=[summary[i] for i in (5,3,4,1,2,0)]
        if style==7:
            rows.append(('kpi',['','В ОБОРОТЕ',money(cash-reserve),'НА РУКАХ',money(cash)]))
            rows.append(('summary',['','ПРИХОД',money(income),'РАСХОД',money(expense)]))
            rows.append(('summary',['','РЕЗЕРВ',money(reserve),'НАЧАЛЬНЫЙ ОСТАТОК',money(round(opening.get(cc,0)*100))]))
        else:
            for label,value in summary:rows.append(('kpi' if label=='Остаток в обороте' else 'summary',['',label,money(value)]))
        if cc=='ARS':
            food=sum(v for n,v in totals.items() if n.casefold()=='продукты')
            rows.extend([('summary',['','Продукты',money(food)]),('summary',['','Количество людей',people or 'Не задано в боте']),('summary',['','Курс ARS за USD',quote[0] if quote else 'Нет курса'])])
            if people and quote and quote[0]:rows.append(('summary',['','Еда на человека в сутки (USD)',food/100/((date.fromisoformat(end)-date.fromisoformat(start)).days+1)/people/quote[0]]))
        names=list(totals);ranked=sorted(names,key=lambda n:(-totals[n],n.casefold())) if style in (3,4,7) else names
        rows.append(('header',['','Статья расходов','Сумма','Доля','Индикатор']))
        for n in ranked:
            share=totals[n]/expense if expense else 0;rows.append(('category',['',n,money(totals[n]),round(share*100,2),'█'*round(share*20)]))
        if style==6:
            rows.append(('header',['','Дата','Приход',*names]))
            for day,values in sorted(daily.items()):rows.append(('daily',['',day,money(values.get(None,0)),*[money(values.get(n,0)) for n in names]]))
        if style in (1,4,5):
            rows.append(('header',['','Дата','Описание','Приход',*names]));positions={n:i for i,n in enumerate(names)}
            for r in entries:
                v=r['amount_minor'];row=['tx:'+r['uid'],r['day_key'],r['note'],money(v) if v>=0 else '']+['']*len(names)
                if v<0:row[4+positions[r['category'] or 'Без статьи']]=money(-v)
                rows.append(('record',row))
        else:
            rows.append(('header',['','Дата','Описание','Статья','Приход','Расход']))
            for r in entries:
                v=r['amount_minor'];rows.append(('record',['tx:'+r['uid'],r['day_key'],r['note'],r['category'] or ('Без статьи' if v<0 else ''),money(v) if v>=0 else '',money(-v) if v<0 else '']))
    return rows

def register_rows(data,start,end,style,reserves,people,quote,scale):
    currencies,opening,cats,records=data;days=(date.fromisoformat(end)-date.fromisoformat(start)).days+1
    prefix=[];daily=defaultdict(lambda:defaultdict(lambda:[0,0]))
    if style==14:
        for r in records:daily[r['currency']][r['day_key']][int(r['amount_minor']<0)]+=abs(r['amount_minor'])
    for cc in currencies_order(currencies):
        unit=cc+(' · тыс.' if cc=='ARS' and scale else '')
        if style in (11,12,14,16,18,19):
            prefix.append(('overview_title',['',unit+' · '+start+' — '+end]))
            if style==14:
                prefix.append(('overview_header',['','Дата','Приход','Расход','Чистое движение']))
                for day,(inc,exp) in sorted(daily[cc].items()) or [(start,(0,0))]:prefix.append(('overview_'+cc,['',day,inc/100,exp/100,(inc-exp)/100]))
            else:
                prefix.append(('overview_header',['','Показатель','Сумма']))
                labels=[('Приход','income'),('Расход','expense'),('На руках','cash'),('Резерв','reserve'),('В обороте','working')]
                if style==12:labels=[('Остаток на руках','cash'),('Потрачено','expense'),('Поступило','income'),('Отложено','reserve'),('Доступно','working')]+([('Продукты','food')] if cc=='ARS' else [])
                if style==16:labels=[('Общий остаток на руках','cash'),('Остаток в обороте','working'),('Приход за период','income'),('Расход за период','expense'),('Резерв','reserve')]
                if style==18:labels=[('Остаток в обороте','working'),('Резерв','reserve'),('Общий остаток на руках','cash'),('Баланс на начало','opening'),('Приход за период','income'),('Расход за период','expense'),('Чистое движение','net')]
                if style==19:labels=[('Баланс на начало','opening'),('Приход','income'),('Расход','expense'),('Баланс на конец','cash'),('Контроль баланса','audit'),('Количество операций','count')]
                for label,key in labels:prefix.append(('overview_'+cc,['',label,key+':'+cc]))
            prefix.append(('blank',[]))
    table,_=weekly.layout(*data,{},days=days,reserves=reserves,quote=quote,people=people,scale=scale,first_row=2+len(prefix),compact_summary=style in EXTENDED_STYLES)
    if style in (11,12,16,18,19):
        positions={key:i for i,key in enumerate(table,2+len(prefix))}
        for kind,vals in prefix:
            if kind.startswith('overview_') and kind not in ('overview_title','overview_header'):
                key,cc=vals[2].split(':',1)
                if key=='audit':
                    a=positions['header:'+cc]+1;b=positions['total:'+cc]-1
                    vals[2]=weekly.Formula(f'=D{positions["opening:"+cc]}+SUM(D{a}:D{b})-SUM(E{a}:{weekly.col(3+len(table["header:"+cc][4:]))}{b})-D{positions["cash:"+cc]}' if len(table['header:'+cc])>4 else f'=D{positions["opening:"+cc]}+SUM(D{a}:D{b})-D{positions["cash:"+cc]}')
                elif key=='net':vals[2]=weekly.Formula(f'=D{positions["income:"+cc]}-D{positions["expense:"+cc]}')
                elif key=='count':vals[2]=weekly.Formula(f'=COUNTIF(A{positions["header:"+cc]+1}:A{positions["total:"+cc]-1},"tx:*")')
                else:vals[2]=weekly.Formula('=D'+str(positions[vals[2]]))
    return prefix+[(k.split(':',1)[0],v) for k,v in table.items()]

def extended_charts(rows,scale,with_charts=True):
    positions={vals[0]:i for i,(_,vals) in enumerate(rows,2) if vals and vals[0]};charts=[]
    for cc in [key.split(':',1)[1] for key in positions if key.startswith('section:')]:
        unit=cc+(' · тыс.' if scale and cc=='ARS' else '');factor='/1000' if with_charts and scale and cc=='ARS' else ''
        names=rows[positions['header:'+cc]-2][1][4:];total=positions['total:'+cc]
        categories=[(name,weekly.Formula(f'={weekly.col(j)}{total}{factor}')) for j,name in enumerate(names,4)] or [('Нет расходов',0)]
        movement=[(label,weekly.Formula(f'=D{positions[key+":"+cc]}{factor}')) for label,key in [('Баланс на начало','opening'),('Приход','income'),('Расход','expense'),('Остаток','cash')]]
        for title,typ,values in [('Расходы по статьям','BAR',categories),('Движение средств','COLUMN',movement)]:
            if with_charts:
                rows.append(('chart_title',['',unit+' · '+title]));begin=len(rows)+1
                rows.append(('chart_header',['','Статья' if typ=='BAR' else 'Показатель',unit]));rows.extend(('chart_data',['',name,value]) for name,value in values)
                end=len(rows)+1;charts.append((cc+' · '+title+' ('+unit+')',typ,begin,end,1,2,begin,4));rows.extend(('blank',[]) for _ in range(max(0,18-(end-begin))))
            else:
                rows.append(('detail_title',['','',unit+' · '+title]));rows.append(('detail_header',['','','Статья' if typ=='BAR' else 'Показатель',unit]));rows.extend(('detail_'+cc,['','',name,value]) for name,value in values);rows.append(('blank',[]))
    return rows,charts

def chart_rows(data,start,end,style,reserves,people,quote,scale):
    table,headers=weekly.layout(*data,{},days=(date.fromisoformat(end)-date.fromisoformat(start)).days+1,reserves=reserves,quote=quote,people=people,scale=scale,first_row=38 if style==9 else 2)
    table_rows=[(k.split(':',1)[0],v) for k,v in table.items()];panel=[('blank',[]) for _ in range(36)]
    panel[0]=('chart_title',['','ARS · '+start+' — '+end]);panel[18]=('chart_title',['','USD · '+start+' — '+end]);panel_start=1 if style==9 else 1+len(table_rows)
    rows=panel+table_rows if style==9 else table_rows+panel;charts=[]
    for idx,cc in enumerate(('ARS','USD')):
        div=100000 if cc=='ARS' and scale else 100;unit='тыс. ARS' if div==100000 else cc;totals={n:0 for n in headers[cc]};daily=defaultdict(lambda:[0,0]);income=expense=0
        for r in data[3]:
            if r['currency']!=cc:continue
            v=r['amount_minor'];daily[r['day_key']][int(v<0)]+=abs(v)
            if v<0:totals[r['category'] or 'Без статьи']-=v;expense-=v
            else:income+=v
        rows.append(('chart_title',['',cc+' · статьи · '+unit]));begin=len(rows)+1;rows.append(('chart_header',['','Статья',unit]));rows.extend(('chart_data',['',n,v/div]) for n,v in sorted(((n,v) for n,v in totals.items() if v),key=lambda x:-x[1]) or [('Нет расходов',0)])
        anchor=panel_start+idx*18+1;charts.append((cc+' · Расходы по статьям','PIE' if style==8 else 'BAR',begin,len(rows)+1,1,2,anchor,1))
        rows.append(('chart_title',['',cc+' · движение · '+unit]));begin=len(rows)+1
        if style==8:
            cash=round(data[1].get(cc,0)*100)+income-expense;rows.append(('chart_header',['','Показатель',unit]));rows.extend(('chart_data',['',n,v/div]) for n,v in [('Приход',income),('Расход',expense),('На руках',cash),('Резерв',reserves.get(cc,0)),('В обороте',cash-reserves.get(cc,0))]);last=2
        else:
            rows.append(('chart_header',['','Дата','Приход','Расход']));rows.extend(('chart_data',['',d,i/div,e/div]) for d,(i,e) in sorted(daily.items()) or [(start,(0,0))]);last=3
        charts.append((cc+' · Движение средств','COLUMN',begin,len(rows)+1,1,last,anchor,4))
    return rows,charts

def chart_request(gid,definition):
    title,typ,begin,end,domain,last,row,column=definition
    def source(c,header=True):return {'sourceRange':{'sources':[{'sheetId':gid,'startRowIndex':begin+(not header),'endRowIndex':end,'startColumnIndex':c,'endColumnIndex':c+1}]}}
    spec={'title':title,'fontName':'Arial','backgroundColor':rgb('FFFFFF')}
    if typ=='PIE':spec['pieChart']={'legendPosition':'RIGHT_LEGEND','domain':source(domain,False),'series':source(last,False),'pieHole':0.35}
    else:spec['basicChart']={'chartType':typ,'legendPosition':'BOTTOM_LEGEND' if last-domain>1 else 'NO_LEGEND','headerCount':1,'axis':[{'position':'LEFT_AXIS'},{'position':'BOTTOM_AXIS'}],'domains':[{'domain':source(domain)}],'series':[{'series':source(c),'targetAxis':'BOTTOM_AXIS' if typ=='BAR' else 'LEFT_AXIS','color':rgb(('087F8C','D97706')[c-domain-1])} for c in range(domain+1,last+1)]}
    return {'addChart':{'chart':{'spec':spec,'position':{'overlayPosition':{'anchorCell':{'sheetId':gid,'rowIndex':row,'columnIndex':column},'widthPixels':560,'heightPixels':340}}}}}

def signed_money(scale,expense):
    digits='#,##0,' if scale else '#,##0'
    return {'type':'NUMBER','pattern':('"-"' if expense else '"+"')+digits+';[Red]-'+digits+';0'}

def register_formats(gid,rows,width,style,scale):
    head,ink,pale,ars_gap,usd_gap,gap_height,font=REGISTER_THEMES.get(style,REGISTER_THEMES[13]);req=[];cc='ARS';names=[];block=None;block_width=width;heights=[]
    def fmt(r,c0,c1,**kw):
        if c1>c0:req.append(weekly.formatting(gid,r,r+1,c0,c1,kw))
    def text(size=font,bold=False,color=ink):return {'fontFamily':'Arial','fontSize':size,'bold':bold,'foregroundColor':rgb(color)}
    req.append(weekly.formatting(gid,1,len(rows),1,width,{'backgroundColor':rgb('FFFFFF'),'textFormat':text(),'verticalAlignment':'MIDDLE','numberFormat':weekly.MONEY}))
    for i,(kind,vals) in enumerate(rows):
        if kind=='section':
            cc=vals[0].split(':',1)[1];block=i;block_width=len(rows[i+1][1]);names=rows[i+1][1][4:];fmt(i,1,2 if style==20 else block_width,backgroundColor=rgb(head if style in (17,19,20) else '35665C' if cc=='USD' else head),textFormat=text(16,True,'FFFFFF'));heights.append((i,32))
        elif kind=='header':
            fmt(i,1,block_width,backgroundColor=rgb(head if style==20 else pale),textFormat=text(font,True,'FFFFFF' if style==20 else ink),wrapStrategy='CLIP')
            if style in (12,13,14,15):
                for j,n in enumerate(names,4):fmt(i,j,j+1,backgroundColor=weekly.color(n))
        elif kind in ('gap','gapend','summarygap'):
            fmt(i,1,block_width,backgroundColor=rgb(pale if kind=='summarygap' else usd_gap if cc=='USD' else ars_gap));heights.append((i,gap_height))
        elif kind=='tx':
            if style in (10,11,17,19) and i%2:fmt(i,1,block_width,backgroundColor=rgb('F5F7F9'))
            fmt(i,2,3,wrapStrategy='CLIP')
            for j,v in enumerate(vals[3:],3):
                if v!='':fmt(i,j,j+1,backgroundColor=weekly.color(names[j-4]) if j>=4 and style in (12,13,14,15,20) else rgb('E3F2E6' if j==3 else pale),textFormat=text(font,True))
        elif kind in ('total','cash','working','expense','income','reserve','opening'):
            key=kind in ('total','cash','working');fmt(i,1,block_width,backgroundColor=rgb('DCEFE3' if kind=='working' else 'E6EDF4' if key else pale),textFormat=text(font+1 if key else font,True));fmt(i,3,block_width,textFormat=text(16 if kind=='working' else 14 if key else 12,True));
            if key:heights.append((i,30 if kind=='working' else 26))
        elif kind=='end' and block is not None:
            edge={'style':('DASHED' if cc=='ARS' else 'DOUBLE') if style in EXTENDED_STYLES else 'SOLID_MEDIUM','colorStyle':{'rgbColor':rgb(head)}}
            req.append({'updateBorders':{'range':{'sheetId':gid,'startRowIndex':block,'endRowIndex':i,'startColumnIndex':1,'endColumnIndex':block_width},**{k:edge for k in ('top','bottom','left','right')},**({'innerHorizontal':edge,'innerVertical':edge} if style in EXTENDED_STYLES else {})}});block=None
        elif kind=='detail_title':fmt(i,2,3,backgroundColor=rgb(head),textFormat=text(14,True,'FFFFFF'));heights.append((i,30))
        elif kind=='detail_header':fmt(i,2,4,backgroundColor=rgb(pale),textFormat=text(font,True))
        elif kind.startswith('detail_'):
            currency=kind[7:];fmt(i,2,4,backgroundColor=rgb(pale if i%2 else 'FFFFFF'));fmt(i,3,4,textFormat=text(12,True),numberFormat=signed_money(scale and currency=='ARS',vals[2]!='Приход') if vals[2] not in ('Баланс на начало','Остаток') else weekly.THOUSANDS if scale and currency=='ARS' else weekly.MONEY)
        elif kind in ('chart_title','overview_title'):fmt(i,1,min(width,5 if kind=='overview_title' else width),backgroundColor=rgb(head),textFormat=text(15,True,'FFFFFF'));heights.append((i,30))
        elif kind in ('chart_header','overview_header'):fmt(i,1,min(width,5),backgroundColor=rgb(pale),textFormat=text(font,True))
        elif kind.startswith('overview_'):fmt(i,1,5,backgroundColor=rgb(pale if i%2 else 'FFFFFF'));fmt(i,2,5,numberFormat=weekly.THOUSANDS if scale and kind[9:]=='ARS' and vals[1]!='Количество операций' else weekly.MONEY,textFormat=text(14,True))
        elif kind=='chart_data':fmt(i,2,3,numberFormat=weekly.FOOD_DECIMAL)
        if kind in weekly.FIXED|{'tx'} and kind not in ('section','header','gapend','summarygap','end'):
            fmt(i,3,block_width,numberFormat=weekly.FOOD_DECIMAL if kind=='foodper' else weekly.THOUSANDS if scale and cc=='ARS' and kind not in ('people','rate') else weekly.MONEY)
            if style==20 and kind in ('tx','income','expense','total'):
                if kind in ('tx','income','expense'):fmt(i,3,4,numberFormat=signed_money(scale and cc=='ARS',kind=='expense'))
                if kind in ('tx','total'):fmt(i,4,block_width,numberFormat=signed_money(scale and cc=='ARS',True))
    req.extend([weekly.properties(gid,'COLUMNS',1,2,{'pixelSize':190 if style in EXTENDED_STYLES else 105}),weekly.properties(gid,'COLUMNS',2,3,{'pixelSize':330}),weekly.properties(gid,'COLUMNS',3,width,{'pixelSize':105}),weekly.properties(gid,'ROWS',1,len(rows),{'pixelSize':24})]);req.extend(weekly.properties(gid,'ROWS',i,i+1,{'pixelSize':h}) for i,h in heights)
    return req

def requests(gid,title,marker,rows,style,existing,charts=(),old_charts=(),scale=False):
    rows=[('marker',[marker])]+rows;width=max(12 if charts else 6,max(len(v) for _,v in rows));height=len(rows)
    if width>weekly.MAX_WEEK_COLS or height*width>160000:raise gs.GoogleError('Тестовый лист слишком большой. Выберите меньший период.')
    props={'sheetId':gid,'title':title,'gridProperties':{'rowCount':height,'columnCount':width,'frozenRowCount':1 if style>=8 else min(3,height),'hideGridlines':True}}
    req=[{'deleteEmbeddedObject':{'objectId':i}} for i in old_charts]
    req += [{'updateSheetProperties':{'properties':props,'fields':'title,gridProperties'}}] if existing else [{'addSheet':{'properties':props}}]
    cells=[{'values':[({'userEnteredValue':{'formulaValue':str(v)}} if isinstance(v,weekly.Formula) else gs._cell(v)) if v!='' else {} for v in vals]} for _,vals in rows]
    for (_,vals),r in zip(rows,cells):
        if vals and str(vals[0]).startswith('tx:'):
            for j,cell in enumerate(r['values']):
                if j>=2 and vals[j]!='':cell['note']=str(vals[2])
    req.append({'updateCells':{'range':{'sheetId':gid,'startRowIndex':0,'endRowIndex':height,'startColumnIndex':0,'endColumnIndex':width},'rows':cells,'fields':'userEnteredValue,userEnteredFormat,note'}})
    req.extend([weekly.properties(gid,'ROWS',0,1,{'hiddenByUser':True}),weekly.properties(gid,'COLUMNS',0,1,{'hiddenByUser':True}),weekly.formatting(gid,1,height,1,width,{'wrapStrategy':'CLIP'})])
    if style>=8:req.extend(register_formats(gid,rows,width,style,scale))
    else:
        head,accent,light,ink,alt=map(rgb,PALETTES[style-1]);req.append(weekly.formatting(gid,1,height,1,width,{'backgroundColor':alt,'textFormat':{'fontFamily':'Arial','fontSize':11,'foregroundColor':ink},'numberFormat':{'type':'NUMBER','pattern':'#,##0.##;[Red]-#,##0.##'}}))
        for i,(kind,vals) in enumerate(rows):
            if kind in ('title','section','header','kpi'):req.append(weekly.formatting(gid,i,i+1,1,width,{'backgroundColor':accent if kind=='kpi' else head,'textFormat':{'bold':True,'foregroundColor':rgb('FFFFFF'),'fontSize':14 if kind!='header' else 11}}))
            elif kind in ('summary','category'):
                req.append(weekly.formatting(gid,i,i+1,1,width,{'backgroundColor':light,'textFormat':{'foregroundColor':ink,'bold':kind=='summary'}}))
                if kind=='summary' and vals[1]=='Еда на человека в сутки (USD)':req.append(weekly.formatting(gid,i,i+1,2,3,{'numberFormat':weekly.FOOD_DECIMAL}))
                if style==4 and kind=='category':req.append(weekly.formatting(gid,i,i+1,2,5,{'backgroundColor':{k:light[k]*(1-vals[3]/200)+accent[k]*vals[3]/200 for k in light}}))
        for c,w in enumerate((40,190,320,145,150,125)):req.append(weekly.properties(gid,'COLUMNS',c,c+1,{'pixelSize':w}))
    req.extend(chart_request(gid,c) for c in charts)
    return {'requests':req}

def publish(client,store,cid,sid,scope,kind,a,b,style,guard,today):
    key,title=identity(scope,kind,a,b,style);admission=(sid,key,scope);token=object()
    if ACTIVE.setdefault(admission,token) is not token:raise gs.GoogleError('Этот отчёт уже обновляется.')
    try:
        lo,hi=a,b
        if kind=='all':
            with closing(store.connect(cid)) as db:lo,hi=db.execute('SELECT MIN(day_key),MAX(day_key) FROM ledger').fetchone()
            lo,hi=lo or today,hi or today
        data=weekly.snapshot(store,cid,lo,hi);scale,people=store.google_display(cid);reserves=store.reserve_config(cid);quote=usd_rate.cached();charts=[]
        if style in (8,9):rows,charts=chart_rows(data,lo,hi,style,reserves,people,quote,scale)
        elif style in REGISTER_STYLES:rows=register_rows(data,lo,hi,style,reserves,people,quote,scale)
        else:rows=build_rows(data,lo,hi,style,reserves,people,quote,scale)
        if style in EXTENDED_STYLES:rows,charts=extended_charts(rows,scale,with_charts=style!=20)
        guard();meta=client.call(sid,'?fields=sheets(properties(sheetId,title,gridProperties(rowCount,columnCount)),charts(chartId))').get('sheets',[])
        marker='Pereprava managed v1 '+hashlib.sha256(f'{sid}:{scope}:{key}'.encode()).hexdigest()[:24]
        legacy=(f'Тест {style} · '+('Все даты' if kind=='all' else a+' — '+b)+' · '+scope)[:100]
        import google_live as live
        known=live.binding(store,cid,sid,scope,key)
        prop=live.resolve_owned(client,sid,scope,key,title,legacy,[x['properties'] for x in meta],known)
        gid=prop['sheetId'] if prop else secrets.randbelow(2_000_000_000)+1
        old_charts=[c['chartId'] for x in meta if x['properties']['sheetId']==gid for c in x.get('charts',[])]
        body=requests(gid,title,marker,rows,style,prop is not None,charts,old_charts,scale);guard();reply=client.call(sid,':batchUpdate',body)
        if len(reply.get('replies',[]))!=len(body['requests']):raise gs.GoogleError('Google не подтвердил обновление тестового листа.')
        guard();live.bind(store,cid,sid,scope,key,gid)
        return f'https://docs.google.com/spreadsheets/d/{sid}/edit#gid={gid}'
    finally:ACTIVE.pop(admission,None)
