"""Finance 2.6.9: shared finance UI, with hybrid or reply-only controls.

Telegram cannot edit a ReplyKeyboardMarkup on an existing message. The caller
replaces the panel message on navigation and edits its text on routine finance.
"""
import re
import calendar
import unicodedata
from datetime import date
from html import escape

MONTHS=('январь','февраль','март','апрель','май','июнь','июль','август','сентябрь','октябрь','ноябрь','декабрь')


def fmt(minor:int)->str:
    sign='−' if minor<0 else ''
    v=abs(minor)
    whole=f'{v//100:,}'.replace(',',' ')
    return (sign if v//100 else '')+whole


def fmt_summary(minor):
    # Presentation only: truncate fractional currency units towards zero.
    whole=abs(int(minor))//100
    return ('−' if minor<0 and whole else '')+f'{whole:,}'.replace(',','.')


def short_date(value):
    try:return date.fromisoformat(value).strftime('%d.%m.%y')
    except (ValueError,TypeError):return str(value or '')


def switch_caption(label, enabled):
    """Switch labels describe stored state, never the next action."""
    return f'{"🟢" if enabled else "🔴"} {label}: {"ВКЛ" if enabled else "ВЫКЛ"}'


def switch_commands(label):
    # A repeated old button requests the same target, not a second inversion.
    return {switch_caption(label, state): not state for state in (False, True)}


def selected_caption(label, selected):
    return ('✅ ' if selected else '⬜ ') + label


def choice_commands(choices):
    return {caption: value for label, value in choices.items()
            for caption in (selected_caption(label, True), selected_caption(label, False))}


PEER_SWITCH = switch_commands('Пинг')
RUNNING_SWITCH = switch_commands('Показать резерв')
RUNNING_LINE_SWITCH = switch_commands('Описание в строку')
CURRENCY_CHOICES = {'Полное окно':'visible','Краткий баланс':'compact','Без окна':'silent','Общий режим':'inherit'}
PEER_UNITS = {'Сек':'сек','Мин':'мин','Час':'час'}


def keyboard(rows):
    """Bottom Telegram keyboard. Never inline_keyboard/callback_data."""
    return {'keyboard':[[{'text':label} for label in row] for row in rows],
            'resize_keyboard':True, 'is_persistent':False, 'one_time_keyboard':False,
            'input_field_placeholder':'Сумма валюта описание — или выберите кнопку'}


def _currencies(store,cid,currency):
    codes=store.currencies(cid)
    if not codes:return (currency or 'ARS'),[currency or 'ARS']
    return (currency if currency in codes else codes[0]),codes


# The operation format is a presentation-only preference, shared by currencies.
OP_STYLE_HOME='🎨 Отображение операций'
OP_STYLE_NAMES={1:'Компактный',2:'Отдельные блоки',3:'Двухстрочный',
                4:'Суммы столбиком',5:'Моноширинная таблица',
                6:'Финансовый минимализм',7:'Колонки с описанием',0:'Как было'}
OP_STYLE_BUTTONS={('Как было' if n==0 else f'🎨 {n} · {name}'):n for n,name in OP_STYLE_NAMES.items()}
OP_SINGLE_ON='🟢 В одну строку: ВКЛ'
OP_SINGLE_OFF='⚪ В одну строку: ВЫКЛ'
OP_BOLD_ON='🟢 Жирные суммы: ВКЛ'
OP_BOLD_OFF='🔴 Жирные суммы: ВЫКЛ'
def operation_bold_state(style,value=-1):
    return style in (1,2,3,6) if value not in (0,1) else bool(value)
# Approximate display budget; Telegram provides no viewport/font metrics.
OP_LINE_WIDTH=28
OP_LINE_WIDTHS=(40,36,32,28,24,20)
OP_WIDTH_BUTTONS={f'📏 Ширина строки: {w}':w for w in OP_LINE_WIDTHS}
OP_ORDER_CHOICES={'⬆️ Порядок: снизу вверх':0,'⬇️ Порядок: сверху вниз':1}
OP_SUMMARY_CHOICES={'⬆️ Итоги: над операциями':0,'⬇️ Итоги: под операциями':1}
OP_ORDER_COMMANDS={label:1-value for label,value in OP_ORDER_CHOICES.items()}
OP_SUMMARY_COMMANDS={label:1-value for label,value in OP_SUMMARY_CHOICES.items()}
OP_WINDOW_CHOICES={'📄 Операции: как сейчас':0,'📄 Операции: в одном окне':1}
OP_BALANCE_CHOICES={'🧮 Остатки: как сейчас':0,'🧮 Остатки: в скобках':1}
OP_WINDOW_COMMANDS={label:1-value for label,value in OP_WINDOW_CHOICES.items()}
OP_BALANCE_COMMANDS={label:1-value for label,value in OP_BALANCE_CHOICES.items()}


def operation_page_limit(panel,kind):
    # Conservative bounds for Telegram's 4096 visible characters and keyboard size.
    normal,wide={'operations':(7,40),'running':(10,24),'category':(6,20),'report':(9,16)}[kind]
    if not panel.get('operations_one_window'):return normal
    if kind=='running' and panel.get('running_inline_balance') and not panel.get('running_reserve'):return 50
    return wide


ARS_SWITCH=switch_commands('Показывать ARS')
OP_STYLE_CONTROLS={*ARS_SWITCH,*OP_WINDOW_COMMANDS,*OP_BALANCE_COMMANDS,*OP_ORDER_COMMANDS,*OP_SUMMARY_COMMANDS,OP_STYLE_HOME,OP_SINGLE_ON,OP_SINGLE_OFF,OP_BOLD_ON,OP_BOLD_OFF,*OP_WIDTH_BUTTONS,*OP_STYLE_BUTTONS,*(f'✅ {t}' for t in OP_STYLE_BUTTONS)}

def operation_line_width(value):
    return value if isinstance(value,int) and value in OP_LINE_WIDTHS else OP_LINE_WIDTH

def next_operation_line_width(value):
    return OP_LINE_WIDTHS[(OP_LINE_WIDTHS.index(operation_line_width(value))+1)%len(OP_LINE_WIDTHS)]


def operation_style(value):
    return value if isinstance(value,int) and value in OP_STYLE_NAMES else 4


def _display_width(value):
    return sum(0 if unicodedata.category(ch) in ('Mn','Me','Cf') else
               2 if unicodedata.east_asian_width(ch) in ('W','F') else 1 for ch in value)


def _short_description(value,budget):
    if _display_width(value)<=budget:return value
    if budget<=1:return '…'
    used=0;chars=[]
    for ch in value:
        size=_display_width(ch)
        if used+size>budget-1:break
        chars.append(ch);used+=size
    return ''.join(chars).rstrip()+'…'


def ars_suffix(panel,currency):
    return ' ARS' if currency=='ARS' and panel.get('show_ars') else ''


def display_entries(entries,panel,currency):
    # The display currency is never written to the ledger or the edit draft.
    suffix=ars_suffix(panel,currency)
    return [dict(r,display_currency=suffix) for r in entries] if suffix else entries


def _operation_lines(entries,style,single_line=False,line_width=OP_LINE_WIDTH):
    """Generate complete HTML rows. Escape all user-supplied text once.

    No business mutation, no sorting, no network. Only styles 4–7 use dot
    grouping; the decimal comma stays unchanged. Styles 4/5/7 use monospace
    numeric fields. Single-line mode limits estimated display width, not pixels.
    """
    style=operation_style(style)
    line_width=operation_line_width(line_width)
    dots=style>=4
    def amount(r):
        v=fmt(abs(r['amount_minor']))
        return (v.replace(' ','.') if dots else v)+r.get('display_currency','')
    width=max((len(amount(r)) for r in entries),default=0)
    id_width=max((len('#'+str(r['month_number'])) for r in entries),default=0)
    for r in entries:
        value=amount(r); ident='#'+str(r['month_number']); minor=r['amount_minor']
        symbol='➕' if minor>0 else '➖' if minor<0 else '⚪'
        circle='🟢' if minor>0 else '🔴' if minor<0 else '⚪'
        sign='+' if minor>0 else '−' if minor<0 else ' '
        # Preserve single-line structure even for multiline notes/categories.
        note=' '.join(str(r.get('note') or '').split())[:65] or 'Без описания'
        cat=' '.join(str(r.get('category_name') or '').split())[:28]
        warn=' 🔴 неясное число' if r.get('ambiguous') else ''
        label=escape(note); category=f' <i>({escape(cat)})</i>' if cat else ''
        desc=label+category+warn
        num=f'<code>{escape(ident)}</code>'
        if single_line:
            # Keep amount, ID and ambiguity warning; shorten only description.
            # Estimate visible text, not HTML markup/escaped entities.
            full_note=' '.join(str(r.get('note') or '').split()) or 'Без описания'
            full_cat=' '.join(str(r.get('category_name') or '').split())
            warning='🔴 ' if r.get('ambiguous') else ''
            if style==0:
                prefix=f'{symbol} {ident} {value} · '
                markup=f'{symbol} {num} {value} · '
            elif style==1:
                prefix=f'{symbol} {value} │ {ident} · '
                markup=f'{symbol} <b>{value}</b> │ {num} · '
            elif style==2:
                prefix=f'{circle} {sign.strip()}{value} · {ident} · '
                markup=f'{circle} <b>{sign.strip()}{value}</b> · {num} · '
            elif style==3:
                prefix=f'{circle} {value} ┊ {ident} · '
                markup=f'{circle} <b>{value}</b> ┊ {num} · '
            elif style==4:
                number=value.rjust(width);pid=ident.ljust(id_width)
                prefix=f'|{pid}|{symbol}{number} · '
                markup=f'|<code>{escape(pid)}</code>|{symbol}<code>{number}</code> · '
            elif style in (5,7):
                prefix=ident.ljust(id_width)+' │ '+(sign+value).rjust(width+1)+' │ '
                markup=f'<code>{escape(prefix)}</code>'
                if minor==0:warning='⚪ '+warning
            else:
                prefix=f'{circle} {ident} · {sign.strip()}{value} · '
                markup=f'{circle} {num} · <b>{sign.strip()}{value}</b> · '
            budget=line_width-_display_width(prefix+warning)
            # Prioritize the actual note. Never show a fragment of a category.
            shortened=_short_description(full_note,budget)
            category_suffix=f' ({full_cat})' if full_cat else ''
            if shortened==full_note and _display_width(full_note+category_suffix)<=budget:
                shortened+=category_suffix
            # A mandatory numeric prefix can exceed even the estimated budget.
            if style==5:
                line=f'<code>{escape(prefix+warning+shortened)}</code>\n'
            else:
                line=markup+warning+escape(shortened)+'\n'
            yield line
            continue
        if style==0:
            # Exact pre-2.7.28 layout, including original note/category limits.
            label=escape(str(r.get('note') or '')[:65] or 'Без описания')
            cat=escape(str(r.get('category_name') or '')[:28])
            line=f'{symbol} {num} {value} · {label}'+(f' <i>({cat})</i>' if cat else '')+warn+'\n'
        elif style==1:
            line=f'{symbol} <b>{value}</b> │ {desc}\n<i>{escape(ident)}</i>\n\n'
        elif style==2:
            line=f'{circle} <b>{sign.strip()}{value}</b>\n{desc} · {num}\n\n'
        elif style==3:
            line=f'{circle} <b>{value}</b> ┊ {num}\n└ {desc}\n\n'
        elif style==4:
            line=f'|<code>{escape(ident.ljust(id_width))}</code>|{symbol}<code>{value.rjust(width)}</code> · {desc}\n'
        elif style==5:
            plain=note+(f' ({cat})' if cat else '')+warn
            line=f'<code>{escape(ident.ljust(id_width)+" │ "+(sign+value).rjust(width+1)+" │ "+plain)}</code>\n'
            if minor==0:line=line.rstrip('\n')+' ⚪\n'
        elif style==6:
            line=f'{circle} <b>{sign.strip()}{value}</b> · {desc} {num}\n━━━━━━━━━━━━━━━\n'
        else:
            prefix=ident.ljust(id_width)+' │ '+(sign+value).rjust(width+1)+' │'
            line=f'<code>{escape(prefix)}</code> {desc}\n'
            if minor==0:line=line.rstrip('\n')+' ⚪\n'
        yield line


def operation_lines(entries,style,single_line=False,line_width=OP_LINE_WIDTH,bold=-1):
    style=operation_style(style)
    for line in _operation_lines(entries,style,single_line,line_width):
        if bold not in (0,1) or operation_bold_state(style)==bool(bold):
            yield line;continue
        if not bold:
            # Existing styles 1/2/3/6 only bold the numeric field.
            yield line.replace('<b>','',1).replace('</b>','',1);continue
        if style==0:
            yield re.sub(r'(</code> )([\d., ]+(?: ARS)?)( · )',r'\1<b>\2</b>\3',line,count=1);continue
        # Telegram forbids bold overlapping code. Use separate bold numeric
        # span and figure-space padding; exact mono alignment remains when off.
        if style==4:
            yield re.sub(r'(<\/code>\|[^<]+)<code>([\d., ]+(?: ARS)?)</code>',lambda m:m[1]+'<b>'+m[2].replace(' ','\u2007')+'</b>',line,count=1);continue
        if style in (5,7):
            yield re.sub(r'<code>([^<]*? │ )([ +−\d.,]+(?: ARS)?)( │[^<]*)</code>',lambda m:'<code>'+m[1]+'</code><b>'+m[2].replace(' ','\u2007')+'</b><code>'+m[3]+'</code>',line,count=1);continue
        yield line


def operation_style_view(style,single_line=False,line_width=OP_LINE_WIDTH,bold=-1,ascending=False,summary_after=False,one_window=False,inline_balance=False,show_ars=False):
    style=operation_style(style)
    line_width=operation_line_width(line_width)
    sample=[dict(month_number=n,amount_minor=a,note=t,category_name='',ambiguous=False)
            for n,a,t in [(198,317300000,'по курсу 1670'),(199,-97690000,'холодильник'),(200,-690000,'хлеб')]]
    if single_line:sample[0]['note']='по курсу 1670, обмен валюты для текущих расходов'
    if not ascending:sample.reverse()
    selected=OP_STYLE_NAMES[style] if style==0 else f'{style} · {OP_STYLE_NAMES[style]}'
    text=(f'🎨 <b>Отображение операций</b>\nВыбран: {selected}\nВ одну строку: {"ВКЛ" if single_line else "ВЫКЛ"}\n\n'
          '🧾 <b>Предпросмотр · ARS</b>\n'+''.join(operation_lines(display_entries(sample,{'show_ars':show_ars},'ARS'),style,single_line,line_width,bold)).rstrip()+
          '\n\nВыберите оформление. Суммы и записи не изменяются. Telegram поддерживает только обычный и жирный шрифт; промежуточной жирности нет.'+
          (f'\nШирина: {line_width} знакомест. Нажимайте «Ширина строки», чтобы подобрать размер под экран. Фактическая ширина зависит от шрифта.' if single_line else ''))
    rows=[[(('✅ ' if style==n else '')+caption)] for caption,n in OP_STYLE_BUTTONS.items()]
    rows.append([OP_SINGLE_ON if single_line else OP_SINGLE_OFF])
    rows.append([OP_BOLD_ON if operation_bold_state(style,bold) else OP_BOLD_OFF])
    rows.append([list(OP_ORDER_CHOICES)[int(bool(ascending))]])
    rows.append([list(OP_SUMMARY_CHOICES)[int(bool(summary_after))]])
    rows.append([switch_caption('Показывать ARS',show_ars)])
    rows.append([list(OP_WINDOW_CHOICES)[int(bool(one_window))]])
    rows.append([list(OP_BALANCE_CHOICES)[int(bool(inline_balance))]])
    text+='\n\nСписок операций: '+('максимум в одном окне (если не помещается — страницы)' if one_window else 'обычные страницы')
    text+='\nОстатки: '+('сумма (остаток), без описания' if inline_balance else 'описание и остаток отдельной строкой')
    if single_line:rows.append([f'📏 Ширина строки: {line_width}'])
    rows.append(['⬅️ Настройки','🏠 Сегодня'])
    return text,keyboard(rows)


def dashboard(store,cid,day,currency,page=0,currency_page=0,notice='',owner_id=None,style=None,single_line=None,line_width=None,bold=None,*,panel=None):
    try:date.fromisoformat(day)
    except ValueError:day=date.today().isoformat()
    if panel is None:panel=store.panel(cid)
    ascending=bool(panel.get("operation_ascending"))
    summary_after=bool(panel.get("summary_after"))
    if hasattr(store,'dashboard_data'):
        currency,currencies,s,entries,has_more,reserve,count=store.dashboard_data(cid,day,currency,ascending)
    else:
        currency,currencies=_currencies(store,cid,currency)
        s=store.summary(cid,day,currency)
        entries,has_more=store.day_movements(cid,day,currency,ascending=ascending)
        reserve=store.reserve_summary(cid,currency,s['chat_balance'])
        count=store.day_operation_count(cid,day,currency) if has_more else len(entries)
    text=(f'💼 <b>ПЕРЕПРАВА · ФИНАНСЫ 2.7.77</b>\n'
        f'📅 <b>{day[8:10]}.{day[5:7]}.{day[:4]}</b> · <b>{escape(currency)}</b>\n\n')
    totals=(f'🌅 На начало дня: <b>{fmt_summary(s["opening"])}</b>\n'
        f'🔻 Расход за день: <b>{fmt_summary(s["expense"])}</b>\n'
        f'🔺 Приход за день: <b>{fmt_summary(s["income"])}</b>\n'
        f'🌙 На конец дня: <b>{fmt_summary(s["closing"])}</b>\n'
        f'🏦 Остаток чата: <b>{fmt_summary(s["chat_balance"])}</b>\n\n')
    if reserve['enabled']:
        totals+=f'🧳 Гомонковые: <b>{fmt_summary(reserve["target"])}</b>\n'
        if reserve['effective']!=reserve['target']:totals+=f'Доступно в резерве: <b>{fmt_summary(reserve["effective"])}</b>\n'
        totals+=f'💵 В обороте: <b>{fmt_summary(reserve["available"])}</b>\n\n'
    if not summary_after:text+=totals
    if notice:text+='ℹ️ '+escape(notice[:220])+'\n\n'
    text+=f'🧾 <b>{count} Операций выбранного дня:</b>\n'
    if not entries:text+='Пока нет операций.\n'
    else:
        # Telegram's text limit is 4096. Show every movement that fits; never
        # jump to a second "operations arrow" screen. Large days are exportable.
        truncated=False
        if style is None:style=panel.get('operation_style',4)
        if single_line is None:single_line=panel.get('operation_single_line',0)
        if line_width is None:line_width=panel.get('operation_line_width',OP_LINE_WIDTH)
        if bold is None:bold=panel.get('operation_bold',-1)
        for line in operation_lines(display_entries(entries,panel,currency),style,single_line,line_width,bold):
            if len(text)+len(line)+(len(totals) if summary_after else 0)>3650:
                truncated=True
                break
            text+=line
        if has_more or truncated:
            text+='\n… Не все записи помещаются в окно Telegram. Полный список — ⚙️ Настройки → 📤 Экспорт.\n'
    if summary_after:text+='\n'+totals
    # The day view offers frequently used currency buttons; all currencies via picker.
    rows=[]
    for i in range(0,min(len(currencies),8),4):
        rows.append([('✅ ' if cc==currency else '💱 ')+cc for cc in currencies[i:i+4]])
    if len(currencies)>8:rows.append(['💱 Валюты'])
    rows.append(['◀️ День','📅 Календарь','День ▶️'])
    rows.append(['📊 Месяц','📚 Расходы по статьям'])
    rows.append(['🧳 Гомонок','🧮 После каждой операции'])
    rows.append(['✏️ Операции','⚙️ Финансы валюты'])
    rows.append(['🏠 Сегодня','💱 Валюты'])
    rows.append(['➕ Операция','ℹ️ Помощь'])
    if owner_id is not None and int(cid)==int(owner_id):
        rows.append(['⚙️ Настройки'])
    else:
        rows.append(['⚙️ Настройки'])
    return text,keyboard(rows),currency


def month_finance_view(store,cid,month,currency,offset=0,*,panel=None):
    currency,_=_currencies(store,cid,currency)
    report=store.month_summary(cid,month,currency)
    text=f'📊 <b>Месяц: {escape(month)} · {escape(currency)}</b>\n\n'
    totals=(f'🌅 Начало месяца: <b>{fmt(report["opening"])}</b>\n'
          f'🔻 Расход: <b>{fmt(report["expense"])}</b>\n'
          f'🔺 Приход: <b>{fmt(report["income"])}</b>\n'
          f'🌙 Конец месяца: <b>{fmt(report["closing"])}</b>\n\n'
          '<b>Статьи расходов этого месяца:</b>\n')
    if panel is None:panel=store.panel(cid)
    summary_after=bool(panel.get('summary_after'))
    if not report['articles']:totals+='Нет расходов.\n'
    else:
        for article in report['articles']:
            totals+=f'• {escape(article["name"][:32])}: {fmt(article["expense_minor"])} · {article["record_count"]} операций\n'
    if not summary_after:text+=totals
    text+='\n<b>Операции месяца:</b>\n'
    ascending=bool(panel.get('operation_ascending'));offset=max(0,int(offset))
    def line(row,day):
        prefix=(('\n' if day else '')+f'<b>{short_date(row["day_key"])}</b>\n') if row['day_key']!=day else ''
        return prefix+f'{fmt(row["amount_minor"])}{ars_suffix(panel,currency)} {escape(" ".join(str(row["note"]).split())[:80])}\n'
    budget=3650-len(text)-(len(totals) if summary_after else 0);rows=store.month_movements(cid,month,currency,offset,1251,ascending)
    used=0;day='';count=0
    for row in rows[:1250]:
        value=line(row,day)
        if used+len(value)>budget:break
        text+=value;used+=len(value);day=row['day_key'];count+=1
    if not count:text+='Нет операций на этой странице.\n'
    nav=[]
    if offset:
        start=max(0,offset-1250);previous=store.month_movements(cid,month,currency,start,offset-start,ascending)
        n=0;size=0;day=''
        for row in reversed(previous):
            value=line(row,day)
            if size+len(value)>budget:break
            size+=len(value);day=row['day_key'];n+=1
        nav.append(f'◀️ Записи месяца · {max(0,offset-max(1,n))}')
    if count<len(rows):nav.append(f'Записи месяца ▶️ · {offset+count}')
    if count:text+=f'\nЗаписи {offset+1}–{offset+count}'
    if summary_after:text+='\n\n'+totals
    return text,keyboard([['◀️ Месяц','Месяц ▶️']]+([nav] if nav else [])+[['⬅️ К дню','📅 Календарь'],['🏠 Сегодня','💱 Валюты'],['🧳 Гомонок','📚 Расходы по статьям']])


def month_view(year,month,selected,transaction_days=()):
    if not (2000<=year<=2100 and 1<=month<=12):
        return 'Некорректная дата',keyboard([['🏠 Сегодня']])
    text=(f'📅 <b>Календарь · {MONTHS[month-1]} {year}</b>\n'
          '• — в этом дне есть финансовые операции выбранной валюты.\n'
          'Выберите число на нижней клавиатуре.\n'
          'После выбора откроются операции соответствующего дня.')
    weeks=calendar.Calendar(firstweekday=0).monthdayscalendar(year,month)
    days=set(transaction_days)
    rows=[['Пн','Вт','Ср','Чт','Пт','Сб','Вс']]
    for week in weeks:
        cells=[]
        for d in week:
            if not d:
                cells.append('·')
            else:
                current=f'{year:04d}-{month:02d}-{d:02d}'
                cells.append(('✅' if current==selected else '')+('•' if current in days else '')+f'{d:02d}')
        rows.append(cells)
    rows.append(['◀️ Месяц','Месяц ▶️'])
    rows.append(['⬅️ К дню','🏠 Сегодня'])
    return text,keyboard(rows)


def currency_view(store,cid,selected,page=0):
    curr,codes=_currencies(store,cid,selected)
    codes=sorted(set(codes)|{'ARS','USD','EUR','BRL','UYU'})
    max_page=max(0,(len(codes)-1)//20)
    page=max(0,min(int(page),max_page))
    text=(f'💱 <b>Валюты</b> · {page+1}/{max_page+1}\n\n'
          'Выберите валюту в нижнем меню, чтобы увидеть остатки и операции выбранного дня.\n'
          f'Текущая: <b>{escape(curr)}</b>')
    buttons=[]
    visible=codes[page*20:page*20+20]
    for i in range(0,len(visible),4):
        buttons.append([('✅ ' if cc==curr else '💱 ')+cc for cc in visible[i:i+4]])
    pager=[]
    if page>0:pager.append('◀️ Валюты')
    if page<max_page:pager.append('Валюты ▶️')
    if pager:buttons.append(pager)
    buttons.append(['➕ Другая валюта','⚙️ Финансы валюты'])
    buttons.append(['🗑 Убрать валюту с окна'])
    buttons.append(['⬅️ К дню','🏠 Сегодня','📚 Расходы по статьям'])
    return text,keyboard(buttons)


def currency_remove_view(store,cid,page=0):
    codes=store.unused_currencies(cid)
    page=max(0,min(int(page),max(0,(len(codes)-1)//20)))
    rows=[[f'🗑 Валюта {cc}' for cc in codes[i:i+4]] for i in range(page*20,min(len(codes),(page+1)*20),4)]
    nav=[]
    if page:nav.append('◀️ Убрать валюты')
    if len(codes)>(page+1)*20:nav.append('Убрать валюты ▶️')
    if nav:rows.append(nav)
    rows.append(['💱 Валюты','🏠 Сегодня'])
    return ('🗑 <b>Убрать валюту с окна</b>\nВыберите валюту без операций. Настройки и статьи не удаляются. Первая операция вернёт кнопку автоматически.'+('\nНет валют для удаления.' if not codes else ''),keyboard(rows))


def category_details(store,cid,catid,day,currency,page=0,*,panel=None):
    cat=store.category(cid,catid,currency)
    if not cat:return article_report_view(store,cid,day,day,currency)
    currency,_=_currencies(store,cid,currency)
    stat=store.category_stat(cid,catid,day,currency)
    monthly=store.category_month_stat(cid,catid,day[:7],currency)
    if panel is None:panel=store.panel(cid)
    entries,more=store.entries(cid,day,currency,page,category_id=catid,limit=operation_page_limit(panel,'category'),ascending=bool(panel.get('operation_ascending')))
    text=(f'📁 <b>{escape(cat["name"])}</b>\n'
          f'📅 {escape(short_date(day))} · {escape(currency)}\n\n')
    totals=(f'🔻 Расход: <b>{fmt(stat["expense"])}</b>\n'
          f'🔺 Приход: <b>{fmt(stat["income"])}</b>\n'
          f'🔢 Операций: {stat["count"]}\n'
          f'📆 Расход за {day[:7]}: <b>{fmt(monthly["expense"])}</b> · операций: {monthly["count"]}\n\n'
          + ('Системная статья: расходы без назначенной категории.\n\n' if catid==0 else f'🔑 <b>Ключевые слова:</b> '+(escape(', '.join(cat['keywords'])) if cat['keywords'] else 'ещё не заданы')+'\n\n')
          )
    if not panel.get('summary_after'):text+=totals
    text+='🧾 <b>Операции статьи за выбранный день:</b>\n'
    for entry in entries:
        sign='+' if entry['amount_minor']>0 else '−'
        text+=f'• {sign}{fmt(abs(entry["amount_minor"]))}{ars_suffix(panel,currency)} {escape(entry["note"][:55])}\n'
    if not entries:text+='Нет операций.\n'
    if panel.get('summary_after'):text+='\n'+totals
    rows=([['📚 Отчёт без статьи']] if catid==0 else [['✏️ Название и ключи'],['✏️ Название','🔑 Ключевые слова'],['🗑 Удалить статью']])
    pager=[]
    if page:pager.append('◀️ Записи статьи')
    if more:pager.append('Записи статьи ▶️')
    if pager:rows.append(pager)
    rows.append(['⬅️ Все статьи','🏠 Сегодня'])
    rows.append(['📅 Календарь','💱 Валюты'])
    return text,keyboard(rows)


def prompt(title,instruction):
    return (f'<b>{escape(title)}</b>\n\n{escape(instruction)}\n\n'
            'Введите ответ обычным сообщением. Команда «❌ Отмена» прекращает изменение.',
            keyboard([['❌ Отмена','🏠 Сегодня']]))


def delete_confirmation(cat):
    return (f'🗑 <b>Удалить статью «{escape(cat["name"])}»?</b>\n\n'
            'Финансовые записи и остатки останутся; их привязка к статье будет снята.',
            keyboard([['✅ Удалить статью','❌ Отмена'],['🏠 Сегодня']]))


def operation_prompt():
    return ('➕ <b>Новая операция</b>\n\n'
            'Напишите в поле ввода сумму и назначение (валюта необязательна): '
            '<code>-1200 ARS бензин</code>, <code>1000 продукты</code> или <code>+500 USD аванс</code>.\n\n'
            'После отправки сумма сохранится отдельной строкой и откроется сегодняшний день.',
            keyboard([['🏠 Сегодня','📅 Календарь','📚 Расходы по статьям'],['ℹ️ Помощь']]))


def help_view():
    return ('💡 <b>Как добавить операцию</b>\n\n'
            '<code>-1200 ARS продукты</code>\n'
            '<code>+500 USD аванс</code>\n'
            '<code>расход 1000 ARS бензин</code>\n'
            '<code>доход 250 EUR перевод</code>\n'
            '<code>1000 продукты</code> — расход в выбранной валюте\n'
            '<code>+20к USD аванс</code> — 20 000 USD\n'
            '<code>-1000 ARS бензин; +20 USD возврат</code> — две валюты\n\n'
            'Управление финансами доступно через кнопки; выбор записи привязан к UID. '
            'Чат содержит одно основное окно бота; нажатия меню бот старается удалять.\n'
            'Команды: /start, /today, /calendar, /categories, /export, /help, /forward, /fincheck. Редактирование и удаление — через кнопки выбранной записи.',
            keyboard([['🏠 Сегодня','⬅️ К дню'],['🔁 Пересылка','💰 Финансы чатов'],['➕ Операция','📤 Экспорт'],['📅 Календарь'],['🧳 Гомонок','📚 Расходы по статьям'],['🧮 После каждой операции','✏️ Операции'],['♻️ Восстановить из файла'],['⚙️ Настройки']]))


def restore_view(status='',pending=False,busy=False,selection_required=False,can_restore_all=False,
                 choices=None,source_page=0):
    text=('♻️ <b>Восстановление из файла · 2.7.77</b>\n\n'
          'В Telegram ответьте на сообщение с документом и нажмите '
          '«♻️ Восстановить из файла».\n'
          'Принимаются только известные расширения и корректное содержимое.\n\n'
          +escape(status or 'Ожидается ответ на сообщение с файлом.'))
    rows=[]
    selection_required=selection_required or bool(choices)
    if pending and not busy:
        if selection_required:
            sources=list(choices or [])
            page=max(0,min(int(source_page),(len(sources)-1)//12 if sources else 0))
            shown=sources[page*12:page*12+12]
            for j in range(0,len(shown),2):
                rows.append([f'📥 Чат {c}' for c in shown[j:j+2]])
            pagination=[]
            if page>0:pagination.append('◀️ Источники')
            if (page+1)*12<len(sources):pagination.append('Источники ▶️')
            if pagination:rows.append(pagination)
            rows.append(['🌐 Весь архив','❌ Отмена восстановления'])
        else:
            rows.append(['♻️ Восстановить из этого файла','❌ Отмена восстановления'])
            if can_restore_all:rows.append(['🌐 Весь архив'])
    elif not busy:rows.append(['♻️ Восстановить из файла','❌ Отмена восстановления'])
    rows.append(['🏠 Сегодня','⬅️ К дню'])
    return text,keyboard(rows)


def reserve_view(store,cid,currency,page=0,*,panel=None):
    currency,_=_currencies(store,cid,currency)
    r=store.reserve(cid,currency)
    text=(f'🧳 <b>Гомонок · {escape(currency)}</b>\n\n'
          f'Режим: {"✅ Включено" if r["enabled"] else "⬜ Выключено"}\n')
    if panel is None:panel=store.panel(cid)
    totals=(f'🎯 Заданный резерв: <b>{fmt(r["target"])}</b>\n'
          f'💼 Реально в резерве: <b>{fmt(r["effective"])}</b>\n'
          f'🏦 На счету: <b>{fmt(r["balance"])}</b>\n'
          f'💵 В обороте: <b>{fmt(r["available"])}</b>\n\n')
    if not panel.get('summary_after'):text+=totals
    text+='Резерв — постоянная цель. Расходы не меняют заданные суммы; доступная часть зависит от баланса.\n\n'
    page=max(0,int(page))
    shown=r['entries'][page*8:(page+1)*8]
    for rec in shown:
        text+=f'• <code>#{rec["id"]}</code> {escape(rec["label"] or "Без имени")} — {fmt(rec["amount_minor"])}{ars_suffix(panel,currency)}\n'
    if len(r['entries'])>(page+1)*8:text+='…далее на следующей странице\n'
    if panel.get('summary_after'):text+='\n'+totals
    rows=[['✅ Включено' if r['enabled'] else '⬜ Выключено'],
          *[[f'🧳 #{rec["id"]} · {rec["label"][:24]}'] for rec in shown],
          ['➕ Добавить резерв','✏️ Изменить резерв'],['📝 Задать гомонковые списком'],['🗑 Удалить резерв'],
          ['💱 Валюты','⬅️ К дню','🏠 Сегодня']]
    pager=[]
    if page:pager.append('◀️ Резервы')
    if len(r['entries'])>(page+1)*8:pager.append('Резервы ▶️')
    if pager:rows.insert(-1,pager)
    return text,keyboard(rows)


def article_report_view(store,cid,start,end,currency,kind='mon',cat=None,page=0,ids=None,min_minor=None,max_minor=None,*,panel=None):
    currency,_=_currencies(store,cid,currency)
    if panel is None:panel=store.panel(cid)
    result=store.article_report(cid,start,end,currency,cat,ids,page,limit=operation_page_limit(panel,'report'),min_minor=min_minor,max_minor=max_minor,ascending=bool(panel.get("operation_ascending")))
    selected=store.category(cid,cat,currency) if cat is not None else None
    text=(f'📚 <b>Расходы по статьям · {escape(currency)}</b>\n'
          f'📅 {escape(short_date(start))} — {escape(short_date(end))}\n'
          f'Режим: {escape({"mon":"Пн–Вс","thu":"Чт–Ср","month":"месяц","custom":"свой период","ids":"выбранные операции"}.get(kind,kind))}'
          + (f' · {escape(selected["name"])}' if selected else '')
          + (' · выбранные ID' if ids is not None else '') + '\n\n')
    totals=(f'🔻 Всего расходов: <b>{fmt(result["total"])}</b>\n\n')
    if min_minor is not None or max_minor is not None:
        text+=f'💰 Сумма расхода: от {fmt(min_minor) if min_minor is not None else "любой"} до {fmt(max_minor) if max_minor is not None else "любой"} {escape(currency)}\n\n'
    for row in result['articles'][:20]:
        totals+=f'• {escape(row["name"][:36])}: {fmt(row["expense_minor"])} ({row["record_count"]})\n'
    if not result['articles']:totals+='Нет расходов за выбранный период.\n'
    if not panel.get('summary_after'):text+=totals
    text+='\n<b>Отдельные операции:</b>\n'
    for rec in result['entries']:
        text+=f'#{rec.get("month_number",rec["id"])} {escape(short_date(rec["day_key"]))}: −{fmt(-rec["amount_minor"])}{ars_suffix(panel,currency)} {escape(rec["note"][:30])}\n'
    if panel.get('summary_after'):text+='\n'+totals
    rows=[['📆 Неделя Пн–Вс','📆 Неделя Чт–Ср'],['📊 Этот месяц','📅 Свой период'],
          ['🔎 Фильтр статьи','📌 Внутренний ID'],['💰 Диапазон сумм'],
          ['➕ Новая статья','↕️ Порядок статей'],['🔄 Применить статьи']]
    if selected:rows.append(['📁 Открыть без статьи'] if cat==0 else ['✏️ Настроить статью'])
    elif cat is None:rows.append(['📁 Без статьи'])
    pg=[]
    if page:pg.append('◀️ Отчёт')
    if result['more']:pg.append('Отчёт ▶️')
    if pg:rows.append(pg)
    rows.append(['🧹 Очистить фильтр','💱 Валюты','⬅️ К дню'])
    return text,keyboard(rows)



def category_filter_label(category):
    return '📁 Фильтр · '+category['name']+(' (пользовательская)' if category['name']=='Без статьи' and category['id']!=0 else '')


def article_filter_view(store,cid,currency,page=0,selected=None):
    cats=store.categories(cid,currency)
    last=max(0,(len(cats)-1)//8)
    page=max(0,min(int(page),last))
    text=(f'🔎 <b>Фильтр по статьям · {escape(currency)}</b>\n'
          'Выберите название статьи на нижней клавиатуре.\n'
          f'Страница {page+1}/{last+1}')
    rows=[['📁 Все расходы'],['📁 Фильтр · Без статьи']]
    if selected==0:text+='\nВыбрана: Без статьи'
    for cat in cats[page*8:page*8+8]:
        rows.append([category_filter_label(cat)])
        if cat['id']==selected:text+='\nВыбрана: '+escape(cat['name'])
    if not cats:text+='\nСтатей пока нет. Добавьте статью в общем меню.'
    pager=[]
    if page:pager.append('◀️ Фильтр статей')
    if page<last:pager.append('Фильтр статей ▶️')
    if pager:rows.append(pager)
    rows.append(['⬅️ К статьям','🏠 Сегодня'])
    return text,keyboard(rows)

def running_view(store,cid,day,currency,page=0,with_reserve=False,*,panel=None):
    currency,_=_currencies(store,cid,currency)
    if panel is None:panel=store.panel(cid)
    out=store.running_day(cid,day,currency,page,limit=operation_page_limit(panel,'running'),ascending=bool(panel.get("operation_ascending")))
    reserve=store.reserve(cid,currency) if with_reserve else None
    target=reserve['target'] if reserve and reserve['enabled'] else 0
    text=f'🧮 <b>Остаток после каждой операции</b>\n📅 {escape(day)} · {escape(currency)}\n\n'
    totals=f'🌅 Начало: {fmt(out["opening"])}\n'
    totals+=f'🧳 Резерв: {"учитывается" if with_reserve and reserve["enabled"] else "не вычитается"}\n'
    if with_reserve and not reserve['enabled']:totals+='Гомонок для этой валюты выключен.\n'
    if not panel.get('summary_after'):text+=totals+'\n'
    for rec in out['rows']:
        val=rec['after']
        available=val-min(max(val,0),target) if with_reserve else val
        if panel.get('running_single_line'):
            prefix=f'#{rec.get("month_number",rec["id"])} {fmt(rec["amount_minor"])}{ars_suffix(panel,currency)}'
            suffix=f' ({fmt(val)})'+(f' · {fmt(available)}' if with_reserve else '')
            note=_short_description(' '.join(str(rec['note']).split()),max(1,operation_line_width(panel.get('operation_line_width'))-_display_width(prefix+suffix)-1))
            text+=prefix+' '+escape(note)+suffix+'\n'
            continue
        if panel.get('running_inline_balance'):
            text+=f'#{rec.get("month_number",rec["id"])} {fmt(rec["amount_minor"])}{ars_suffix(panel,currency)} (<b>{fmt(val)}</b>)'
        else:
            text+=f'#{rec.get("month_number",rec["id"])} {fmt(rec["amount_minor"])}{ars_suffix(panel,currency)} {escape(rec["note"][:30])}\n  ↳ Остаток: <b>{fmt(val)}</b>'
        if with_reserve:text+=f' · в обороте {fmt(available)}'
        text+='\n'
    if not out['rows']:text+='Операций нет.\n'
    if panel.get('summary_after'):text+='\n'+totals
    nav=[]
    if page:nav.append('◀️ Остатки')
    if out['more']:nav.append('Остатки ▶️')
    rows=[]
    if nav:rows.append(nav)
    rows.extend([['◀️ День','День ▶️'],[switch_caption('Показать резерв',with_reserve)],[switch_caption('Описание в строку',bool(panel.get('running_single_line')))],
                 ['⬅️ К дню','📅 Календарь','✏️ Операции']])
    return text,keyboard(rows)


def operation_caption(rec,action='edit',selected=False,duplicate=False,show_ars=False):
    """Compact finance row label; use UID for actions, not visible numbering."""
    prefix=('✏️ ' if action=='edit' else ('✅🗑 ' if selected else '🗑 '))
    suffix=(f' ·#{rec.get("month_number",rec["id"])}' if duplicate else '')
    value=fmt(rec['amount_minor'])+(' ARS' if show_ars else '')
    note=' '.join(str(rec.get('note') or '').split()) or 'Без описания'
    allowed=max(0,58-len(prefix)-len(value)-len(suffix)-1)
    if len(note)>allowed:
        note=note[:max(0,allowed-1)].rstrip()+'…'
    return prefix+value+' '+note+suffix


def operation_caption_rows(rows,selected=(),show_ars=False):
    """Labels are unique on the visible page; duplicate text gets a month number."""
    selected=set(selected)
    base=[(operation_caption(r,'edit',show_ars=show_ars),operation_caption(r,'delete',r['id'] in selected,show_ars=show_ars)) for r in rows]
    pairs=[]
    for i,rec in enumerate(rows):
        dup=any(i!=j and (base[i][0]==base[j][0] or base[i][1]==base[j][1]) for j in range(len(rows)))
        pairs.append((rec,operation_caption(rec,'edit',duplicate=dup,show_ars=show_ars),
                      operation_caption(rec,'delete',rec['id'] in selected,duplicate=dup,show_ars=show_ars)))
    return pairs


def operations_view(store,cid,day,currency,page=0,selected=(),is_today=None,*,panel=None,anchor=None):
    if is_today is None:is_today=(day==date.today().isoformat())
    currency,_=_currencies(store,cid,currency)
    if panel is None:panel=store.panel(cid)
    rows,more=store.entries(cid,day,currency,page,limit=operation_page_limit(panel,'operations'),ascending=bool(panel.get("operation_ascending")),anchor=anchor)
    stable=panel.get("interface_mode") in ("inline","hybrid","mini")
    text=f'✏️ <b>Управление операциями</b>\n{escape(day)} · {escape(currency)}\n\n'
    selected=set(selected)
    for r in rows:
        text+=f'{"•" if stable else "✅" if r["id"] in selected else "🗑"} #{r.get("month_number",r["id"])} {fmt(r["amount_minor"])}{ars_suffix(panel,currency)} {escape(r["note"][:35])}\n'
    day_empty=not rows and page==0
    if not rows and page>0:
        first,_=store.entries(cid,day,currency,0,limit=1)
        day_empty=not first
    if not rows:
        text+=('За сегодня нет расходов и приходов.\n' if is_today and day_empty else
               'Нет операций за выбранный день.\n' if day_empty else
               'На этой странице записей нет. Вернитесь назад.\n')
    else:
        text+='\nВыберите запись кнопкой ✏️ или отметьте её ☑️ для удаления.'
    buttons=[[f'🗑 Выбранные ({len(selected)})','❌ Отмена удаления']]
    if day_empty and is_today:
        buttons.append(['📭 За сегодня нет расходов'])
    pairs=operation_caption_rows(rows,selected,bool(ars_suffix(panel,currency)))
    buttons.extend([[edit_caption,delete_caption] for _r,edit_caption,delete_caption in pairs])
    direct={}
    for rec,edit_caption,delete_caption in pairs:
        for action,label in (('e',edit_caption),('t',delete_caption)):
            if re.fullmatch(r'[a-f0-9]{32}',rec['uid']):direct[label]=f'o:{action}:{rec["uid"]}:{rec["revision"]}'
    direct.update({f'🗑 Выбранные ({len(selected)})':'o:confirm','❌ Отмена удаления':'o:cancel'})
    if more and rows:direct['Список записей ▶️']=f'o:next:{rows[-1]["id"]}:{page}'
    if page and rows:direct['◀️ Список записей']=f'o:prev:{rows[0]["id"]}:{page}'
    pager=[]
    if page:pager.append('◀️ Список записей')
    if more:pager.append('Список записей ▶️')
    if pager:buttons.append(pager)
    buttons.append(['◀️ День','День ▶️'])
    buttons.append(['⬅️ К дню','📅 Календарь','🏠 Сегодня'])
    markup=keyboard(buttons)
    if stable:markup['direct_actions']=direct
    return text,markup



def record_edit_view(rec):
    return (f'✏️ <b>Запись #{rec.get("month_number",rec["id"])} · {escape(rec["currency"])}</b>\n\n'
            f'📅 {escape(rec["day_key"])}\n'
            f'💰 Сумма: <b>{fmt(rec["amount_minor"])}</b>\n'
            f'📝 {escape(rec["note"] or "Без описания")}\n'
            f'🔐 UID: <code>{escape(rec["uid"][:36])}</code>\n\n'
            + ('Изменение пересланной операции затронет только этот чат, не оригинал Telegram.'
             if str(rec.get('event_key') or '').startswith('fwd:') else
             'Выберите изменение. Исходное сообщение пользователя Telegram не переписывается.'),
            keyboard([['✏️ Изменить запись','📅 Изменить дату'],
                      ['📁 Назначить статью'],
                      ['🗑 Удалить запись','❌ Отмена'],['⬅️ К операциям','🏠 Сегодня']]))



def record_edit_draft(rec,target_chat_id=None):
    """An edit is committed ONLY when this UID/revision marker is retained.

    Dropping the marker cancels the edit; a normal financial input is NEW.
    """
    amount=int(rec['amount_minor'])
    sign='+' if amount>0 else '-'
    minor=abs(amount)
    plain=str(minor//100)+(f',{minor%100:02d}' if minor%100 else '')
    current=f'{sign}{plain} {rec["currency"]} {rec["note"]}'.strip()
    group_target=(f':{int(target_chat_id)}' if target_chat_id is not None and int(target_chat_id)<0 else '')
    return f'✏️UID:{rec["uid"]}:{int(rec["revision"])}{group_target}\n{current}'

def record_delete_view(rec):
    return (f'🗑 <b>Удалить #{rec.get("month_number",rec["id"])}?</b>\n'
            f'{fmt(rec["amount_minor"])} {escape(rec["currency"])} · {escape(rec["note"])}\n\n'
            + ('Удалится финансовая запись только в этом чате; у источника она останется.'
             if str(rec.get('event_key') or '').startswith('fwd:') else
             'Удалится эта финансовая запись; связанные копии будут синхронизированы отдельно.'),
            keyboard([['✅ Удалить запись','❌ Отмена'],['⬅️ К операциям']]))


def category_sort_view(store,cid,currency,selected_id=None):
    cats=store.categories(cid,currency)
    text=f'↕️ <b>Порядок статей · {escape(currency)}</b>\nВыберите статью, затем её новую позицию.\n\n'
    rows=[]
    for i,c in enumerate(cats[:40],1):
        text+=f'{"✅" if selected_id==c["id"] else "▫️"} {i}. {escape(c["name"])}\n'
    if selected_id:
        for i in range(0,min(len(cats),40),5):
            rows.append([f'Позиция {j}' for j in range(i+1,min(i+6,len(cats)+1))])
    else:
        for c in cats[:40]:rows.append([f'↕️ #{c["id"]} · {c["name"][:30]}'])
    rows.append(['⬅️ Все статьи','❌ Отмена'])
    return text,keyboard(rows)


def reserve_item_view(item):
    return (f'🧳 <b>Гомонок #{item["id"]} · {escape(item["currency"])}</b>\n'
            f'Название: {escape(item["label"] or "Без имени")}\n'
            f'Цель: <b>{fmt(item["amount_minor"])}</b>\n\n'
            'Изменение резерва не создаёт расход и не изменяет баланс.',
            keyboard([['✏️ Изменить резерв','🗑 Удалить резерв'],
                      ['⬅️ К Гомонку','❌ Отмена']]))


def category_assign_view(store,cid,currency):
    rows=[[f'📁 #{c["id"]} · {c["name"][:30]}'] for c in store.categories(cid,currency)]
    rows.extend([['📁 Без статьи'],['❌ Отмена','⬅️ К операциям']])
    return (f'📁 <b>Назначить статью · {escape(currency)}</b>\n'
            'Выберите статью для выбранного расхода. Она сохранится и после изменения описания.',
            keyboard(rows))


def currency_mode_view(store,cid,currency):
    mode=store.currency_view_mode(cid,currency,'inherit')
    # Read the explicit override directly to distinguish inherited settings.
    db=store.connect(cid)
    try:
        x=db.execute('SELECT view_mode FROM finance_currency_modes WHERE currency=?',(currency,)).fetchone()
        mode=x[0] if x else 'inherit'
    finally:db.close()
    labels={'inherit':'Общий режим','visible':'Полное окно','compact':'Краткий баланс','silent':'Без окна'}
    return (f'⚙️ <b>Финансы валюты · {escape(currency)}</b>\n\n'
            f'Режим экрана: <b>{labels[mode]}</b>\n'
            'Здесь настраивается только отображение этой валюты.\n'
            'Общий выключатель финансов чата и маршруты пересылки остаются отдельными.',
            keyboard([[selected_caption(label,mode==CURRENCY_CHOICES[label]) for label in ('Полное окно','Краткий баланс')],
                      [selected_caption(label,mode==CURRENCY_CHOICES[label]) for label in ('Без окна','Общий режим')],
                      ['💱 Валюты','⬅️ К дню']]))


def bulk_confirm_view(records,ascending=True,summary_after=False,show_ars=False):
    records=sorted(records,key=lambda r:(r["day_key"],r["id"]),reverse=not ascending)
    ids=[r['id'] for r in records]
    totals={}
    for r in records:
        totals[r['currency']]=totals.get(r['currency'],0)+r['amount_minor']
    text=('🗑 <b>Подтвердить массовое удаление?</b>\n\n'
          f'Операций: <b>{len(records)}</b>\n'
          'Выбрано по постоянным UID; месячные номера показаны ниже.\n')
    summary=''.join(f'{escape(currency)}: изменение общего баланса на {fmt(-amount)}\n' for currency,amount in sorted(totals.items()))
    if not summary_after:text+=summary
    text+='\n'
    for r in records[:12]:
        text+=f'• #{r.get("month_number",r["id"])} {escape(r["day_key"])} {fmt(r["amount_minor"])}{ars_suffix({'show_ars':show_ars},r['currency'])} {escape(r["note"][:30])}\n'
    if len(records)>12:text+=f'…и ещё {len(records)-12}\n'
    if summary_after:text+='\n'+summary
    text+='\nВсе выбранные записи удалятся одной транзакцией. Затем будет запущена синхронизация пересланных копий.'
    return text,keyboard([['✅ Удалить выбранное','❌ Отмена удаления'],['⬅️ К дню']])


def compact_balance_view(store,cid,day,currency):
    currency,_=_currencies(store,cid,currency)
    s=store.summary(cid,day,currency)
    reserve=store.reserve_summary(cid,currency,s['chat_balance'])
    extra=(f'\n🧳 Гомонковые: {fmt_summary(reserve["target"])}\n💵 В обороте: {fmt_summary(reserve["available"])}' if reserve['enabled'] else '')
    return (f'🧮 <b>Финансы · кратко · {escape(currency)}</b>\n📅 {escape(day)}\n'
            f'🌅 Начало: {fmt_summary(s["opening"])}\n🔻 Расход: {fmt_summary(s["expense"])}\n'
            f'🔺 Приход: {fmt_summary(s["income"])}\n🌙 Конец: {fmt_summary(s["closing"])}\n'
            f'🏦 По чату: <b>{fmt_summary(s["chat_balance"])}</b>'+extra,
            keyboard([['📋 Полное окно','🧮 После каждой операции'],
                      ['🧳 Гомонок','📚 Расходы по статьям']]+[['⚙️ Настройки','🏠 Сегодня']]))


INTERFACE_HOME='🎛 Интерфейс'
INTERFACE_MODES={'⌨️ Нижняя':'lower','🔀 Гибрид':'hybrid','🔘 Под сообщением':'inline'}
WINDOW_MODES={'🪟 Одно окно':'same','🆕 Новое окно':'new'}
INTERFACE_MODULES={'💼 Интерфейс финансов':'finance','🔁 Интерфейс пересылки':'forward','⏰ Интерфейс напоминалки':'reminder'}
WORDS_SWITCH=switch_commands('Духовные слова')
INLINE_DAYS_SWITCH=switch_commands('Дни под сообщением')
INTERFACE_CONTROLS={'📱 Mini App','✅ 📱 Mini App',*WORDS_SWITCH,*INLINE_DAYS_SWITCH,INTERFACE_HOME,*INTERFACE_MODULES,*INTERFACE_MODES,*WINDOW_MODES,*(f'✅ {x}' for x in (*INTERFACE_MODULES,*INTERFACE_MODES,*WINDOW_MODES))}

def interface_view(panel,allow_forward=True,allow_mini=False):
    if panel.get('view_screen')!='interface_module':
        return ('🎛 <b>Интерфейс бизнес-модулей</b>\nВыберите модуль.',keyboard([[k] for k,v in INTERFACE_MODULES.items() if allow_forward or v!='forward']+[['⬅️ Настройки']]))
    module=panel.get('interface_module','finance');mode=panel.get('interface_mode','lower');window=panel.get('window_mode','new');visibility=panel.get('keyboard_mode','manual')
    rows=[[('✅ ' if mode==v else '')+k for k,v in INTERFACE_MODES.items()],
          [('✅ ' if window==v else '')+k for k,v in WINDOW_MODES.items()],
          [('✅ ' if visibility==v else '')+k for k,v in KEYBOARD_MODES.items()]]
    if module=='finance' and allow_mini:rows.insert(1,[('✅ ' if mode=='mini' else '')+'📱 Mini App'])
    rows.append([switch_caption('Духовные слова',panel.get('spiritual_words',1))])
    if module=='finance':rows.append([switch_caption('Дни под сообщением',panel.get('inline_days',0))])
    title=next(k for k,v in INTERFACE_MODULES.items() if v==module)
    return (f'<b>{title}</b>\nНастройки выбранного модуля.',keyboard(rows+[[INTERFACE_HOME],['⬅️ Настройки']]))

KEYBOARD_HOME='⌨️ Нижняя клавиатура'
KEYBOARD_MODES={'⌨️ Постоянная':'persistent','⌨️ Сворачиваемая':'manual','⌨️ Автоматическая':'auto'}
KEYBOARD_CONTROLS={KEYBOARD_HOME,*KEYBOARD_MODES,*(f'✅ {label}' for label in KEYBOARD_MODES)}


def keyboard_mode_view(mode,panel=None):
    panel=panel or {}
    if mode not in KEYBOARD_MODES.values():mode='manual'
    return ('⌨️ <b>Нижняя клавиатура</b>\n\n'
            'Постоянная — всегда видна.\n'
            'Сворачиваемая — открывается и закрывается вручную.\n'
            'Автоматическая — сворачивается после нажатия; бот повторно отправляет её при обновлении меню.'), keyboard([[('✅ ' if value==mode else '')+label for label,value in KEYBOARD_MODES.items()],[switch_caption('Духовные слова',panel.get('spiritual_words',1))]]+([[switch_caption('Дни под сообщением',panel.get('inline_days',0))]] if panel.get('interface_module','finance')=='finance' else [])+[['⬅️ Настройки','🏠 Сегодня']])


def settings_view(peer,mega,group=False):
    """Common settings only. MEGA and peer controls have own screens."""
    if group:
        return '⚙️ <b>Настройки чата</b>',keyboard([[OP_STYLE_HOME],[INTERFACE_HOME],[KEYBOARD_HOME],['📤 Экспорт','♻️ Восстановить из файла'],['🏠 Сегодня','ℹ️ Помощь']])
    if peer is None:
        return ('⚙️ <b>Личные настройки</b>\n\n'
                'Личные финансовые базы независимы.\n'
                'Общую пересылку и облако настраивает системный владелец.'), \
               {**keyboard([['🏠 Сегодня','ℹ️ Помощь']]),
                'keyboard':[[{'text':'📲 Подключить мою группу',
                    'request_chat':{'request_id':2688,'chat_is_channel':False,'bot_is_member':True}}],
                    [{'text':'📊 Google Excel'},{'text':'⚙️ Режимы Google'}],[{'text':OP_STYLE_HOME}],[{'text':INTERFACE_HOME}],[{'text':KEYBOARD_HOME}],[{'text':'📤 Экспорт'},{'text':'♻️ Восстановить из файла'}],[{'text':'🏠 Сегодня'},{'text':'ℹ️ Помощь'}]]}
    return ('⚙️ <b>Настройки системного владельца</b>\n\n'
            '☁️ MEGA — архивы, критический журнал, просмотр и скачивание.\n'
            '🌐 Второй сервер — адрес, включение и интервал пинга.\n\n'
            'Общие настройки не смешиваются с финансовыми настройками валют.'), \
           keyboard([['☁️ MEGA','🌐 Второй сервер'],['📊 Google Excel','🧠 Память'],['⚙️ Режимы Google'],[OP_STYLE_HOME],[INTERFACE_HOME],[KEYBOARD_HOME],['📤 Экспорт','♻️ Восстановить из файла'],['🏠 Сегодня','ℹ️ Помощь']])


def peer_settings_view(peer):
    p=peer.settings();stats=peer.stats
    text=(f'🌐 <b>Второй сервер</b>\n\n'
          f'Адрес: <code>{escape(p["url"] or "не задан")}</code>\n'
          f'Статус: {"✅ включено" if p["enabled"] else "⬜ выключено"}\n'
          f'Интервал: <b>{int(p["interval"])} сек</b>\n'
          f'Последняя проверка: {"❌ ошибка" if stats.get("last_error") else "✅ успешна" if stats.get("last_ok") else "—"}\n'
          f'Успешных: {stats["ok"]}, ошибок: {stats["fail"]}\n\n'
          'Настройка пинга не сохраняет финансовые базы Render.')
    return text,keyboard([
        [switch_caption('Пинг',p['enabled']),'🌐 Адрес сервера'],
        ['⏱ Интервал','📡 Проверить связь'],['⬅️ Настройки','🏠 Сегодня']])


def mega_settings_view(status, listing=None, loading=False, page=0, folder="", total=0):
    """The owner sees only safe metadata; network operations run in background."""
    stamp=status.get('last_uploaded') or 0
    when=(__import__('datetime').datetime.fromtimestamp(stamp).strftime('%d.%m.%Y %H:%M')
          if stamp else 'нет')
    text=('☁️ <b>MEGA · Финансовые резервные данные</b>\n\n'
          f'Состояние: {"✅ активно" if status.get("active") else "⚠️ нет соединения"}\n'
          f'Критических событий в локальной очереди: <b>{status.get("pending",0)}</b>\n'
          f'Последняя отправка: {when}\n'
          'Снимки: каждые 12 часов, предыдущие — в archive.\n'
          'Срочный журнал — отдельный сетевой поток.\n'
          '🔄 Обновить MEGA — отправить свежий снимок всех баз, не просто список.\n'
          '📂 Файлы MEGA — открыть хранилище и скачать файл.\n\n')
    text+=('📸 Последний полный снимок: '+
           (__import__('datetime').datetime.fromtimestamp(status['full_last']).strftime('%d.%m.%Y %H:%M')
            if status.get('full_last') else 'не загружался')+'\n')
    text+='🔌 Транспорт: '+escape(str(status.get('transport','cli')).upper())+'\n'
    if status.get('rcd'):
        rc=status['rcd'];text+=f"RCD: {'✅ работает' if rc.get('running') else '⚠️ остановлен'} · запусков: {rc.get('starts',0)}\n"
    if status.get('megacmd'):
        mc=status['megacmd'];text+=f"MEGAcmd: {'✅ сессия инициализирована' if mc.get('running') else '⚠️ не готов'} · входов: {mc.get('starts',0)}\n"
    if status.get('last_critical_ms') is not None:
        text+=f"⚡ Последняя критическая загрузка: {status['last_critical_ms']} мс\n"
    detail=status.get('last_critical_detail') or {}
    module_pending=status.get('module_pending')
    if module_pending is not None:
        text+=('Локально, ожидают MEGA: финансы '+str(module_pending.get('finance',0))
               +' · пересылка '+str(module_pending.get('forwarding',0))
               +' · интерфейс '+str(module_pending.get('ui',0))+'\n')
    if detail:
        age=detail.get('oldest_age_ms_est')
        text+=('Подтверждено MEGA: '+escape(str(detail.get('module','')))
               +' · seq '+str(detail.get('through_seq',0))+'\n')
        text+=('Последний пакет: '+escape(str(detail.get('module','')))+' · '+str(detail.get('changes',0))+' событий\n'
               +'Подготовка: '+str(detail.get('prepare_ms',0))+' мс · загрузка: '+str(detail.get('upload_ms',0))+' мс\n')
        if age is not None:text+='Возраст старейшего события до подтверждения (≈): '+str(age)+' мс\n'
    if status.get('critical_retry_pending'):
        text+='⚠️ Модулей ожидают повтора: '+str(status['critical_retry_pending'])+'\n'
        if status.get('critical_errors'):text+='Причины: '+escape(', '.join(status['critical_errors']))+'\n'
    if status.get('restore_snapshot_pending'):text+='⏳ После ручного восстановления: снимок ожидает подтверждения MEGA.\n'
    if status.get('snapshot_running'):text+='⏳ Сейчас отправляется полный снимок.\n'
    if status.get('last_error'):text+='⚠️ Последняя ошибка: '+escape(str(status['last_error']))+'\n'
    if status.get('setup_problem'):text+='❌ Подключение: '+escape(str(status['setup_problem']))+'\n'
    text+='📁 Папка: '+escape(str(status.get('remote_dir') or 'не задана'))+'\n\n'
    buttons=[['📂 Файлы MEGA','🔄 Обновить MEGA'],['📸 Снимок сейчас'],['⬅️ Настройки','🏠 Сегодня']]
    if loading:text+='⏳ Запрашиваю список в фоновом потоке.\n'
    if listing is not None:
        if not listing:
            text+='Файлов нет либо список пока не получен.\n'
        else:
            count=len(listing);page=max(0,min(page,(count-1)//8))
            text+=f'📂 <b>Папка: /{escape(folder or "корень MEGA бота")}</b>\n'
            text+=f'Объектов: {total or count}, показано {count} · страница {page+1}/{(count-1)//8+1}\n'
            if total>count:text+='Большая папка: доступны последние 300 объектов.\n'
            for index in range(page*8,min(count,(page+1)*8)):
                f=listing[index]
                title=f['path'].split('/')[-1]
                kind='📁' if f.get('is_dir') else '📥'
                size=round(f.get('size',0)/1024)
                text+=f'{index+1}. {kind} {escape(title[:46])}'+('\n' if f.get('is_dir') else f' · {size} КБ\n')
                buttons.insert(-2,[f'{kind} MEGA {index+1} · {title[:28]}'])
            pager=[]
            if page:pager.append('◀️ MEGA')
            if (page+1)*8<count:pager.append('MEGA ▶️')
            if pager:buttons.insert(-2,pager)
    if listing is not None:
        buttons.insert(-2,['🔃 Список MEGA'])
    if folder:buttons.insert(-2,['⬆️ MEGA'])
    return text,keyboard(buttons)


def peer_url_view():
    return ('🌐 <b>Адрес второго сервера</b>\n\n'
            'Отправьте адрес https://имя-сервиса.onrender.com или «-» для очистки.\n'
            'Финансовые операции и MEGA не ждут ответа второго сервера.',
            keyboard([['⬅️ Второй сервер','🏠 Сегодня']]))


def peer_interval_view(digits,unit):
    count=int(digits or '0')
    factor={'сек':1,'мин':60,'час':3600}.get(unit,1)
    value=count*factor
    text=(f'<b>⏱ Второй сервер · Интервал</b>\n\n'
          f'Набрано: <b>{escape(digits or "0")} {escape(unit)}</b> '
          f'({value} сек)\n'
          'Нажимайте цифры 0–9, выберите единицу и сохраните.\n'
          'Допустимый интервал: 1–86400 секунд. Рекомендуется 600 сек.\n'
          'Проверки выполняются независимо от Telegram и базы.')
    rows=[['1','2','3'],['4','5','6'],['7','8','9'],['⌫','0','🧹 Сброс'],
          [selected_caption(label,unit==value) for label,value in PEER_UNITS.items()],['✅ Сохранить интервал'],
          ['⬅️ Второй сервер','🏠 Сегодня']]
    return text,keyboard(rows)


def article_range_view(panel,currency,day):
    lo=panel.get('report_min');hi=panel.get('report_max')
    text=(f'📅 <b>Период и сумма расходов · {escape(currency)}</b>\n\n'
          f'С даты: {escape(short_date(panel.get("report_start") or day))}\n'
          f'По дату: {escape(short_date(panel.get("report_end") or day))}\n'
          f'От суммы: {fmt(lo) if lo is not None else "без ограничения"}\n'
          f'До суммы: {fmt(hi) if hi is not None else "без ограничения"}\n\n'
          'Выберите быстрый период или введите даты. Суммы расходов указываются положительными числами. Границы включаются в отчёт.')
    return text,keyboard([['📅 Сегодня','📅 Последние 7 дней'],['📅 Последние 30 дней','📅 Текущий месяц'],['📅 С даты','📅 По дату'],['📅 Ввести обе даты'],['💰 От суммы','💰 До суммы'],['💰 Снять ограничения сумм'],['✅ Показать расходы','❌ Отмена']])


TIMER_HOME='⏱ Таймеры и автоотмена'

def timer_settings_view(values,selected=None):
    from fast_engine import TIMER_SPECS
    if selected is None:
        return ('⏱ <b>Таймеры этого чата</b>\n\n0 — отключено (для интерфейсных таймеров).\nИзменения применяются к новым действиям. Начатые финансовые транзакции не отменяются.',keyboard([[f'⏱ {i+1}. {label}: {values[key]} сек'] for i,(key,(label,_,_,_)) in enumerate(TIMER_SPECS.items())]+[['⏱ Проверить сервер'],['⬅️ Настройки','🏠 Сегодня']]))
    key=list(TIMER_SPECS)[selected];label,default,lo,hi=TIMER_SPECS[key]
    choices=sorted({x for x in (lo,default,5,10,15,30,60,120,180,300,600,1200,hi) if lo<=x<=hi})
    rows=[[f'⏱ {v} сек' for v in choices[i:i+3]] for i in range(0,len(choices),3)]
    return (f'⏱ <b>{escape(label)}</b>\nТекущее: {values[key]} сек.\nВыберите время или отправьте целое число от {lo} до {hi} секунд.',keyboard(rows+[[TIMER_HOME,'⬅️ Настройки']]))
