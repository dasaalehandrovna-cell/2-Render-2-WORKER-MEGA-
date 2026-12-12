"""Google Sheets reply-keyboard interface; jobs have no dependency on MEGA/UI.
Independent direct jobs; duplicate requests for the same chat/lane are rejected.
"""
from html import escape
import threading
import contextvars
from render_memory import capacity_available
import secrets
import time
import re
from datetime import date,timedelta
from contextlib import closing
import google_sheets as gs
import google_auto as auto
import google_technical as tech
import ui

HOME='📊 Google Excel'
CONNECT='🔗 Подключить Google'
CHECK='🔎 Проверить Google'
DISCONNECT='🔌 Отключить Google'
BACK='⬅️ Google Excel'
OPEN='📄 Открыть таблицу Google'
CANCEL='❌ Отмена Google'
CONFIRM='✅ Отключить таблицу Google'
PERIODS={'📊 Google · День':'day','📊 Google · Неделя Пн–Вс':'week','📊 Google · Неделя Чт–Ср':'thu','📊 Google · Месяц':'month','📊 Google · Снимок всей базы':'all'}
ALL='📊 Google · Вся база'
MODE1='📊 Режим 1'; MODE2='📈 Режим 2'; MODES_HOME='⚙️ Режимы Google'
MODE_KEYS={1:'google_mode_1_enabled',2:'google_mode_2_enabled',3:tech.KEY}
TOGGLES={f'{icon} Режим {n} · {label}':(n,on) for n in (1,2,3) for icon,label,on in [('🟢','Включить',True),('🔴','Выключить',False)]}
STATE_TOGGLES={caption:(n,on) for n in (1,2,3) for caption,on in ui.switch_commands(f'Режим {n}' if n!=3 else 'Режим 3 · TECH').items()}
PERIOD2={'📅 Google · Сегодня':'today','📅 Google · Вчера':'yesterday','📅 Google · Неделя Пн–Вс':'week','📅 Google · Неделя Чт–Ср':'thu','📅 Google · Месяц':'month','📅 Google · Прошлый месяц':'prev_month','📅 Google · Все даты':'all'}
CUSTOM='📆 Google · Свой период'; PREV='◀️ Google · Ранее'; NEXT='Google · Далее ▶️'; APPLY='🔄 Google · Обновить период'
BUTTONS={MODE1,MODE2,MODES_HOME,*TOGGLES,*STATE_TOGGLES,*PERIOD2,CUSTOM,PREV,NEXT,APPLY,HOME,CONNECT,CHECK,DISCONNECT,BACK,OPEN,CANCEL,CONFIRM,ALL,*PERIODS,*auto.BUTTONS,*tech.BUTTONS}
SCREENS={'google_mode1','google_mode2','google_modes','google_home','google_connect','google_disconnect',*auto.SCREENS,*tech.SCREENS}
JOBS={}
PERIOD_JOBS={}
STATUS={}
KEY='google_spreadsheet_id'
CONNECT_TTL=86400
CONNECT_SCREENS={'google_connect','google_connect_share','google_connect_code','google_connect_link'}
STEP_SHARE='➡️ Таблица создана'; STEP_CODE='➡️ Доступ предоставлен'; STEP_LINK='➡️ Код вкладки задан'
OPEN_ALL='📄 Открыть лист «Вся база»'; OPEN_PERIOD='📄 Открыть выбранный лист'; OPEN_LAST='📄 Последний отчёт'; OPEN_1='📂 Файл режима 1'; OPEN_2='📂 Файл режима 2'
CHECK_1='🔎 Проверить режим 1'; CHECK_2='🔎 Проверить режим 2'
BUTTONS.update({STEP_SHARE,STEP_CODE,STEP_LINK,OPEN_ALL,OPEN_PERIOD,OPEN_LAST,OPEN_1,OPEN_2,CHECK_1,CHECK_2})
SCREENS.update(CONNECT_SCREENS)
DISPLAY2='⚙️ Настройки режима 2'; SCALE2='🔢 Чт–Ср ÷1000'; PEOPLE2='👥 Количество людей'; PEOPLE_MANUAL='👥 Из таблицы'
SCALE_FULL='🔢 ARS: как есть'; SCALE_THOUSANDS='🔢 ARS: ÷1000'
BUTTONS.update({DISPLAY2,SCALE2,SCALE_FULL,SCALE_THOUSANDS,PEOPLE2,PEOPLE_MANUAL,'🔢 Суммы: как есть','🔢 Суммы: ÷1000'})
SCREENS.add('google_display2')
SHORT_BUTTONS={
    '1 · День':'📊 Google · День','1 · Месяц':'📊 Google · Месяц',
    '1 · Неделя Пн–Вс':'📊 Google · Неделя Пн–Вс','1 · Неделя Чт–Ср':'📊 Google · Неделя Чт–Ср',
    '1 · Вся база':ALL,'1 · Снимок базы':'📊 Google · Снимок всей базы',
    '2 · Сегодня':'📅 Google · Сегодня','2 · Вчера':'📅 Google · Вчера',
    '2 · Неделя Пн–Вс':'📅 Google · Неделя Пн–Вс','2 · Неделя Чт–Ср':'📅 Google · Неделя Чт–Ср',
    '2 · Месяц':'📅 Google · Месяц','2 · Прошлый месяц':'📅 Google · Прошлый месяц',
    '2 · Свой период':CUSTOM,'2 · Все даты':'📅 Google · Все даты',
    '◀️ Ранее (2)':PREV,'Далее (2) ▶️':NEXT,'🔄 Обновить лист (2)':APPLY,
}
BUTTONS.update(SHORT_BUTTONS)
SHORT_CAPTIONS={v:k for k,v in SHORT_BUTTONS.items()}
def compact_keyboard(rows):
    return ui.keyboard([[SHORT_CAPTIONS.get(t,t) for t in row] for row in rows])

LAST_REPORT={}

def owner_reserved(sid):
    if not sid:return False
    for n in (1,2):
        try:
            if sid==gs.owner_target(n):return True
        except gs.GoogleError:continue
    return False

def sheet_link(sid,gid=None):
    return f'https://docs.google.com/spreadsheets/d/{sid}/edit'+(f'#gid={gid}' if gid is not None else '')

def find_sheet(client,sid,title):
    for entry in client.metadata(sid).get('sheets',[]):
        p=entry.get('properties',{})
        if p.get('title')==title and 'sheetId' in p:return sheet_link(sid,p['sheetId'])
    raise gs.GoogleError('Лист ещё не создан. Сначала обновите выбранный период.')

def selected_title(bot,cid,kind,a,b):
    return gs.operations_titles(auto.scope_for(bot,cid),a,b,weekly=kind=='thu' and gs.period('thu',a)==(a,b),all_data=kind=='all')[0]


def fmt_period(a,b):
    return date.fromisoformat(a).strftime('%d.%m.%Y')+' — '+date.fromisoformat(b).strftime('%d.%m.%Y')


def target(bot,cid,n=1):
    if int(cid)<=0:return ''
    if bot.system_owner(cid):
        sid=gs.owner_target(n)
        return sid
    user=bot.tenant_rules(cid).get_setting(cid,KEY,'')
    if not user:return ''
    sid=gs.sheet_id(user)
    if owner_reserved(sid):raise gs.GoogleError('Таблица владельца зарезервирована. Подключите свою.')
    return sid

def _access(cid,uid):return int(cid)>0 and int(cid)==int(uid)

def mode_enabled(bot,cid,n):
    cid=bot.STORE.finance_id(cid) if hasattr(bot.STORE,'finance_id') else cid
    return bot.tenant_rules(cid).get_setting(cid,MODE_KEYS[n],'0' if n==3 else '1')=='1'

def mode_guard(bot,cid,sid,n,expected_scope=None):
    if hasattr(bot.STORE,'finance_id') and hasattr(bot,'business_id'):
        wanted=bot.STORE.finance_id(cid) if expected_scope is None else expected_scope
        if bot.business_id(cid)!=wanted:raise gs.GoogleError('Контур владельца изменился.')
    if not mode_enabled(bot,cid,n):raise gs.GoogleError('Режим Google выключен.')
    if target(bot,cid,n)!=sid:raise gs.GoogleError('Привязка Google изменилась.')

def selection(bot,cid):
    state=bot.STORE.state(cid,cid) or {}
    try:
        if state.get('action') in ('google_period','google_period_input'):
            kind,a,b=state['record_uid'].split('|');date.fromisoformat(a);date.fromisoformat(b)
            if a<=b:return kind,a,b
    except (ValueError,KeyError):pass
    panel=bot.STORE.panel(cid)
    try:
        kind,a,b=(panel.get('google_period_'+x,'') for x in ('kind','start','end'))
        date.fromisoformat(a);date.fromisoformat(b)
        if kind in ('today','yesterday','week','thu','month','prev_month','custom','all') and a<=b:return kind,a,b
    except (ValueError,TypeError):pass
    return ('thu',*gs.period('thu',bot.today()))

def select(bot,cid,kind,a,b,action='google_period'):
    bot.STORE.update_panel(cid,google_period_kind=kind,google_period_start=a,google_period_end=b)
    bot.STORE.set_state(cid,cid,action,record_uid='|'.join((kind,a,b)))

def choose(kind,day):
    d=date.fromisoformat(day)
    if kind=='today':return gs.period('day',day)
    if kind=='yesterday':return gs.period('day',(d-timedelta(days=1)).isoformat())
    if kind=='prev_month':return gs.period('month',(d.replace(day=1)-timedelta(days=1)).isoformat())
    return gs.period(kind,day)

def shift(kind,a,b,direction):
    if kind=='all':return a,b
    first,last=date.fromisoformat(a),date.fromisoformat(b)
    if kind in ('month','prev_month'):
        return gs.period('month',(first-timedelta(days=1) if direction<0 else last+timedelta(days=1)).isoformat())
    delta=timedelta(days=direction*((last-first).days+1))
    return (first+delta).isoformat(),(last+delta).isoformat()

MONTHS=('Январь','Февраль','Март','Апрель','Май','Июнь','Июль','Август','Сентябрь','Октябрь','Ноябрь','Декабрь')

def period_caption(kind,a,b,short=False):
    if kind=='all':return 'Вся база'
    d,e=date.fromisoformat(a),date.fromisoformat(b)
    if kind in ('month','prev_month'):return MONTHS[d.month-1]+' '+str(d.year)
    if a==b:return d.strftime('%d.%m.%y' if short else '%d.%m.%Y')
    return d.strftime('%d.%m.%Y' if d.year!=e.year else '%d.%m')+'–'+e.strftime('%d.%m' if short and d.year==e.year else '%d.%m.%Y')

NAV_CENTER={'today':'Сегодня','yesterday':'Сегодня','month':'Месяц','prev_month':'Месяц','week':'Пн–Вс','thu':'Чт–Ср','custom':'Свой период','all':'Все даты'}

def nav_labels(kind,a,b):
    labels=[]
    for direction,icon in ((-1,'◀️'),(1,'▶️')):
        try:
            if kind=='all':raise ValueError()
            x,y=shift(kind,a,b,direction);label=period_caption(kind,x,y,True)
        except (ValueError,OverflowError):label='—'
        # Reply keyboards can display newlines differently across clients.
        labels.append(('◀️ '+label if direction<0 else label+' ▶️')+' · 2')
    return [labels[0],'📍 '+NAV_CENTER.get(kind,'Сегодня')+' · 2',labels[1]]

def navigation_control(txt):
    return bool(re.fullmatch(r'(?:◀️ .+|.+ ▶️|📍 .+) · 2',txt))

def view(bot,cid,screen):
    if int(cid)<=0:return ui.help_view()
    if screen in tech.SCREENS:return tech.view(bot,cid,screen)
    if screen in auto.SCREENS:return auto.view(bot,cid,screen)
    email=gs.service_email()
    try:sid=target(bot,cid,2 if screen=='google_mode2' else 1);err=''
    except gs.GoogleError as e:sid='';err=str(e)
    is_owner=bot.system_owner(cid)
    if screen in CONNECT_SCREENS and not is_owner:
        state=bot.STORE.state(cid,cid) or {};code=state.get('record_uid','')
        if not code.startswith('Pereprava-') or time.time()-int(state.get('record_revision') or 0)>CONNECT_TTL:
            return ('🔗 <b>Подключение Google</b>\nКод истёк. Начните подключение заново.',ui.keyboard([[CONNECT],[BACK,'🏠 Сегодня']]))
        foot=[[CANCEL,'🏠 Сегодня']]
        if screen=='google_connect':
            return ('🔗 <b>Google · шаг 1/3</b>\nСоздайте свою таблицу: https://sheets.new\nЗатем нажмите кнопку ниже.',ui.keyboard([[STEP_SHARE]]+foot))
        if screen=='google_connect_share':
            return ('🔗 <b>Google · шаг 2/3</b>\nВ таблице нажмите «Поделиться». Добавьте этот адрес с правами <b>Редактор</b>:\n'+f'<code>{escape(email)}</code>\nНе включайте публичный доступ.',ui.keyboard([[STEP_CODE],[CONNECT]]+foot))
        if screen=='google_connect_code':
            return ('🔗 <b>Google · шаг 3/3</b>\nПереименуйте пустую вкладку в этот код:\n'+f'<code>{escape(code)}</code>\nОтправьте ссылку на таблицу сюда. Код действителен 24 часа.',ui.keyboard([[STEP_LINK],[STEP_SHARE]]+foot))
        return ('🔗 <b>Google · шаг 3/3</b>\nОтправьте ссылку на таблицу. Проверочный лист: '+f'<code>{escape(code)}</code>\nПри ошибке можно повторить, не начиная заново.',ui.keyboard([[STEP_CODE]]+foot))
    if screen=='google_disconnect' and not is_owner:
        return ('🔌 <b>Отключить Google Excel?</b>\nТаблица и её отчёты останутся в Google. '
                'Бот удалит только привязку из своей базы. При необходимости удалите сервисный аккаунт из доступа в Google.',ui.keyboard([[CONFIRM],[CANCEL,'🏠 Сегодня']]))
    if screen=='google_modes':
        lines=['⚙️ <b>Режимы Google</b>'];rows=[]
        for n,label in [(1,'Обычные отчёты и вся база'),(2,'Таблицы по статьям'),(3,'TECH — технические данные')]:
            on=mode_enabled(bot,cid,n);lines.append(f'{"🟢" if on else "🔴"} {n} · {label}: {"ВКЛ" if on else "ВЫКЛ"}')
            rows.append([ui.switch_caption(f'Режим {n}' if n!=3 else 'Режим 3 · TECH',on)])
        return '\n'.join(lines),ui.keyboard(rows+[[BACK,'⚙️ Настройки']])
    if screen=='google_mode1':
        desc='📊 <b>Режим 1 · Обычные отчёты</b>\n'+('🟢 ВКЛ' if mode_enabled(bot,cid,1) else '🔴 ВЫКЛ')
        desc+=' · '+('Файл 1 (Render)' if is_owner else 'Личная таблица')+'\n'+('✅ Таблица задана' if sid else '❌ Таблица не задана')
        day=bot.STORE.panel(cid).get('view_date') or bot.today()
        desc+='\nДата отчётов: '+date.fromisoformat(day).strftime('%d.%m.%Y')+'\nПн–Вс: '+fmt_period(*gs.period('week',day))+'\nЧт–Ср: '+fmt_period(*gs.period('thu',day))+'\nВся база — автоматически; остальные отчёты — разовые снимки.'
        status=auto.STATUS.get(int(cid),{}).get('all','')
        if status:desc+='\nВся база: '+escape(status)
        last=LAST_REPORT.get(cid)
        if last and last[0]==sid:desc+='\nПоследний отчёт: '+escape(last[1])
        rows=[[next(iter(PERIODS)),'📊 Google · Месяц'],['📊 Google · Неделя Пн–Вс','📊 Google · Неделя Чт–Ср'],[ALL,'📊 Google · Снимок всей базы'],[OPEN_ALL,OPEN_LAST],[OPEN_1,CHECK_1],[BACK,'🏠 Сегодня']]
        return desc+('\n⚠️ '+escape(err) if err else ''),compact_keyboard(rows)
    if screen=='google_display2':
        _,people=bot.STORE.google_display(cid)
        return ('⚙️ <b>Настройки режима 2</b>\n\nЛюдей: '+(str(people) if people else 'из таблицы (новые листы: 1)')+'\nМасштаб ARS выбирается на экране нужной недели Чт–Ср при активной валюте ARS. Количество людей действует на листы режима 2 при их обновлении.',ui.keyboard([[PEOPLE2,PEOPLE_MANUAL],[MODE2,BACK,'🏠 Сегодня']]))
    if screen=='google_mode2':
        kind,a,b=selection(bot,cid)
        desc='📈 <b>Режим 2 · По статьям</b>\n'+('🟢 ВКЛ' if mode_enabled(bot,cid,2) else '🔴 ВЫКЛ')
        desc+=' · '+('Таблица Mini App' if is_owner else 'Личная таблица')+'\n'+('✅ Таблица задана' if sid else '❌ Таблица не задана'+('' if is_owner else ''))
        desc+='\nПериод: '+period_caption(kind,a,b)
        desc+='\nЛист: '+escape(selected_title(bot,cid,kind,a,b))
        desc+='\n'+('Недели Чт–Ср обновляются автоматически.' if kind=='thu' else 'Этот период обновляется по кнопке.')
        if (bot.STORE.state(cid,cid) or {}).get('action')=='google_period_input':desc+='\nВведите две даты: ДД.ММ.ГГГГ ДД.ММ.ГГГГ.'
        scale_rows=[]
        if kind=='thu' and gs.period('thu',a)==(a,b) and (bot.STORE.panel(cid).get('currency') or 'ARS')=='ARS':
            scale,_=bot.STORE.google_display(cid,a)
            desc+='\nСуммы ARS выбранного листа: '+('÷1000' if scale else 'как есть')+' (при следующем обновлении).'
            scale_rows=[[SCALE_THOUSANDS if scale else SCALE_FULL]]
        status=auto.STATUS.get(int(cid),{}).get('week','')
        if status:desc+='\nАвто-недели: '+escape(status)
        return desc+('\n⚠️ '+escape(err) if err else ''),compact_keyboard([nav_labels(kind,a,b),[list(PERIOD2)[0],list(PERIOD2)[4]],list(PERIOD2)[2:4],[CUSTOM,list(PERIOD2)[6]],[APPLY,OPEN_PERIOD]]+scale_rows+[[DISPLAY2],[OPEN_2,CHECK_2],[BACK,'🏠 Сегодня']])
    st=STATUS.get(int(cid),'')
    desc='📊 <b>Google Excel</b>\nТаблица: '+('✅ задана' if sid else '❌ не подключена')
    desc+='\n'+' · '.join(f'{label}: {"🟢" if mode_enabled(bot,cid,n) else "🔴"}' for n,label in [(1,'Режим 1'),(2,'Режим 2'),(3,'TECH')])
    if not email:desc+='\n❌ Сервисный аккаунт не настроен'
    if err:desc+='\n⚠️ '+escape(err)
    if int(cid) in JOBS or int(cid) in PERIOD_JOBS:desc+='\n⏳ Запрос выполняется'
    if st and not is_owner:desc+='\n'+escape(st[:160])
    rows=[[MODE1,MODE2],[MODES_HOME]]
    if sid and not is_owner:rows.append([OPEN,CHECK])
    if is_owner:
        try:sid2=target(bot,cid,2)
        except gs.GoogleError:sid2=''
        desc+='\nФайл 1: '+('✅ задан' if sid else '❌ не задан')+' · Файл 2: '+('✅ задан' if sid2 else '❌ не задан')
    if not is_owner:rows.append([CONNECT,DISCONNECT] if sid else [CONNECT])
    rows.append(['🏠 Сегодня','⚙️ Настройки'])
    return desc,ui.keyboard(rows)

def _notify(bot,cid,message):
    bot.safe_call('sendMessage',{'chat_id':cid,'text':message,'disable_web_page_preview':True})

def _run(bot,cid,job,success,*,lane=1):
    cid=int(cid);jobs=PERIOD_JOBS if lane==2 else JOBS
    # Optional jobs only: reject busy requests instead of adding to a queue.
    token=object();scope=bot.STORE.finance_id(cid) if hasattr(bot.STORE,'finance_id') else cid
    accepted=capacity_available() and jobs.setdefault(scope,token) is token
    if not accepted:
        _notify(bot,cid,'⏳ Google уже выполняет запрос. Повторите после завершения.');return
    def work():
        try:
            if hasattr(bot,'business_id') and bot.business_id(cid)!=scope:raise gs.GoogleError('Контур владельца изменился.')
            result=job(); STATUS[cid]='✅ '+success
            _notify(bot,cid,'✅ '+success+('\n'+result if result else ''))
        except gs.GoogleError as exc:
            STATUS[cid]='❌ '+str(exc);_notify(bot,cid,STATUS[cid])
        except Exception as exc:
            bot.LOG.warning('Google action failed chat=%s error=%s',cid,type(exc).__name__)
            STATUS[cid]='❌ Не удалось выполнить запрос Google.';_notify(bot,cid,STATUS[cid])
        finally:
            jobs.pop(scope,None)
    ctx=contextvars.copy_context()
    try:threading.Thread(target=lambda:ctx.run(work),daemon=True,name='google-export').start()
    except Exception:
        jobs.pop(scope,None)
        raise
    _notify(bot,cid,'⏳ Запрос Google запущен отдельно от финансов и MEGA.')

def handle(bot,cid,uid,txt):
    if tech.handle(bot,cid,uid,txt):return True
    if auto.handle(bot,cid,uid,txt):return True
    dynamic=navigation_control(txt)
    if txt not in BUTTONS and not dynamic:return False
    txt=SHORT_BUTTONS.get(txt,txt)
    txt={'🔢 Суммы: как есть':SCALE_FULL,'🔢 Суммы: ÷1000':SCALE_THOUSANDS}.get(txt,txt)
    if not _access(cid,uid):return True  # never expose or configure private tables in group chats
    cid=int(cid);uid=int(uid)
    panel=bot.STORE.panel(cid);screen=panel.get('view_screen')
    if txt==DISPLAY2:
        bot.STORE.clear_state(cid,uid);bot.set_screen(cid,'google_display2');return True
    if txt in (SCALE2,SCALE_FULL,SCALE_THOUSANDS):
        if screen!='google_mode2' or (panel.get('currency') or 'ARS')!='ARS':return True
        kind,a,b=selection(bot,cid)
        if kind!='thu' or gs.period('thu',a)!=(a,b):return True
        # Explicit displayed-state buttons are idempotent on Telegram retries.
        value=int(not bot.STORE.google_display(cid,a)[0]) if txt==SCALE2 else int(txt==SCALE_FULL)
        bot.STORE.set_google_display(cid,'google_thousands',value,week=a)
        bot.MEGA.mark_dirty();bot.set_screen(cid,'google_mode2');return True
    if txt in (PEOPLE2,PEOPLE_MANUAL):
        if screen!='google_display2':return True
        if txt==PEOPLE2:
            bot.STORE.set_state(cid,uid,'google_people_input');bot.render(cid,notice='Введите количество людей целым числом от 1 до 10000.');return True
        bot.STORE.clear_state(cid,uid)
        bot.STORE.set_google_display(cid,'google_people',0)
        bot.MEGA.mark_dirty();bot.set_screen(cid,'google_display2');return True
    if txt==MODES_HOME:
        bot.STORE.clear_state(cid,uid);bot.set_screen(cid,'google_modes');return True
    if txt in TOGGLES or txt in STATE_TOGGLES:
        if screen=='google_modes':
            n,on=(STATE_TOGGLES if txt in STATE_TOGGLES else TOGGLES)[txt]
            scope=bot.STORE.finance_id(cid)
            bot.tenant_rules(scope).set_setting(scope,MODE_KEYS[n],'1' if on else '0')
            bot.MEGA.mark_dirty();bot.set_screen(cid,'google_modes')
        return True
    if txt in (MODE1,MODE2):
        bot.STORE.clear_state(cid,uid)
        if txt==MODE2:select(bot,cid,*selection(bot,cid))
        bot.set_screen(cid,'google_mode1' if txt==MODE1 else 'google_mode2');return True
    if txt==HOME:
        bot.STORE.clear_state(cid,uid);bot.set_screen(cid,'google_home');return True
    if screen not in SCREENS:return True  # stale Google buttons do not become finance
    if txt in (CANCEL,BACK):
        bot.STORE.clear_state(cid,uid);bot.set_screen(cid,'google_home');return True
    if txt==CONNECT:
        if bot.system_owner(cid):
            _notify(bot,cid,'Таблица владельца задаётся только в Render.');return True
        if not gs.service_email():_notify(bot,cid,'Google не настроен системным владельцем.');return True
        if cid in JOBS or cid in PERIOD_JOBS:_notify(bot,cid,'Дождитесь завершения предыдущего запроса Google.');return True
        current=bot.STORE.state(cid,uid) or {}
        if screen in CONNECT_SCREENS and current.get('action')=='google_link' and time.time()-int(current.get('record_revision') or 0)<=CONNECT_TTL:
            bot.set_screen(cid,'google_connect');return True
        code='Pereprava-'+secrets.token_hex(5)
        bot.STORE.set_state(cid,uid,'google_link',record_uid=code,record_revision=int(time.time()))
        bot.set_screen(cid,'google_connect');return True
    if txt in (STEP_SHARE,STEP_CODE,STEP_LINK):
        if screen in CONNECT_SCREENS:
            bot.set_screen(cid,{STEP_SHARE:'google_connect_share',STEP_CODE:'google_connect_code',STEP_LINK:'google_connect_link'}[txt])
        return True
    if txt==DISCONNECT:
        if not bot.system_owner(cid):bot.STORE.clear_state(cid,uid);bot.set_screen(cid,'google_disconnect')
        return True
    if txt==CONFIRM:
        if not bot.system_owner(cid) and screen=='google_disconnect' and cid not in JOBS and cid not in PERIOD_JOBS:
            bot.tenant_rules(cid).set_setting(cid,KEY,'');bot.MEGA.mark_dirty();STATUS.pop(cid,None)
            bot.set_screen(cid,'google_home')
        return True
    if dynamic:
        if screen!='google_mode2':return True
        kind,a,b=selection(bot,cid);labels=nav_labels(kind,a,b)
        if txt not in labels:return True  # stale button is never parsed as money
        if txt==labels[1]:
            if kind in ('custom','all'):return True
            kind={'yesterday':'today','prev_month':'month'}.get(kind,kind)
            select(bot,cid,kind,*choose(kind,bot.today()))
            bot.set_screen(cid,'google_mode2');return True
        txt=PREV if txt==labels[0] else NEXT
    if screen=='google_mode2' and txt in {*PERIOD2,CUSTOM,PREV,NEXT,APPLY}:
        kind,a,b=selection(bot,cid)
        if txt in PERIOD2:
            kind=PERIOD2[txt];select(bot,cid,kind,*choose(kind,bot.today()))
        elif txt==CUSTOM:select(bot,cid,kind,a,b,'google_period_input')
        elif txt in (PREV,NEXT):
            try:select(bot,cid,kind,*shift(kind,a,b,-1 if txt==PREV else 1))
            except (OverflowError,ValueError):_notify(bot,cid,'Граница календаря.')
        else:
            if not mode_enabled(bot,cid,2):_notify(bot,cid,'Режим 2 выключен. Включите его в настройках.');return True
            try:sid=target(bot,cid,2)
            except gs.GoogleError as exc:_notify(bot,cid,'❌ '+str(exc));return True
            if not sid:_notify(bot,cid,'Сначала подключите таблицу.');return True
            if kind=='thu' and gs.period('thu',a)==(a,b):
                auto.request_week(bot.STORE.finance_id(cid),a)
                _notify(bot,cid,'⏳ Запрошено обновление недели Google.')
            else:
                def job():
                    from google_weekly import sync_period
                    lo,hi=a,b
                    if kind=='all':
                        with closing(bot.STORE.connect(cid)) as db:lo,hi=db.execute('SELECT MIN(day_key),MAX(day_key) FROM ledger').fetchone()
                        lo,hi=lo or bot.today(),hi or bot.today()
                    guard=lambda:mode_guard(bot,cid,sid,2)
                    guard();return '\n'.join(sync_period(gs.Client(),bot.STORE,cid,sid,lo,hi,guard,auto.scope_for(bot,cid),all_data=kind=='all'))
                _run(bot,cid,job,'Режим 2 · '+('Все даты' if kind=='all' else fmt_period(a,b))+' · лист обновлён.',lane=2)
        bot.set_screen(cid,'google_mode2');return True
    if screen not in ('google_home','google_mode1','google_mode2'):return True
    if screen=='google_mode2' and txt not in (OPEN,OPEN_PERIOD,OPEN_2,CHECK_2):return True
    if txt in PERIODS or txt==ALL:
        if not mode_enabled(bot,cid,1):_notify(bot,cid,'Режим 1 выключен. Включите его в настройках.');return True
    lane=2 if screen=='google_mode2' else 1
    if txt in (OPEN_2,CHECK_2,OPEN_PERIOD) and lane!=2:return True
    if txt in (OPEN_1,CHECK_1,OPEN_ALL,OPEN_LAST) and lane!=1:return True
    try:sid=target(bot,cid,lane)
    except gs.GoogleError as exc:_notify(bot,cid,'❌ '+str(exc));return True
    if not sid:_notify(bot,cid,'Сначала подключите таблицу.');return True
    if txt in (OPEN_ALL,OPEN_PERIOD,OPEN_LAST) or (txt==OPEN and lane==2):
        if txt==OPEN_LAST:
            last=LAST_REPORT.get(cid)
            _notify(bot,cid,last[2] if last and last[0]==sid else 'Сначала сформируйте отчёт в режиме 1.');return True
        title=selected_title(bot,cid,*selection(bot,cid)) if lane==2 else gs.all_title(auto.scope_for(bot,cid))
        def open_job():
            if target(bot,cid,lane)!=sid:raise gs.GoogleError('Привязка Google изменилась.')
            client=gs.Client()
            try:return find_sheet(client,sid,title)
            except gs.GoogleError:
                identity=gs.operations_identity(auto.scope_for(bot,cid),title) if lane==2 else None
                legacy=identity[1] if identity else ('Переправа · Вся база '+auto.scope_for(bot,cid) if lane==1 else None)
                if not legacy:raise
                return find_sheet(client,sid,legacy)
        _run(bot,cid,open_job,'Ссылка на лист: '+title,lane=lane);return True
    if txt in (OPEN,OPEN_1,OPEN_2):
        _notify(bot,cid,sheet_link(sid));return True
    if txt==ALL:
        auto.request_all(bot.STORE.finance_id(cid));bot.set_screen(cid,'google_mode1');return True
    if txt in (CHECK,CHECK_1,CHECK_2):
        if lane==1:_run(bot,cid,lambda:gs.Client().verify(sid),'Доступ редактора Google подтверждён.')
        else:_run(bot,cid,lambda:gs.Client().verify(sid),'Доступ редактора режима 2 подтверждён.',lane=2)
        return True
    if txt in PERIODS:
        kind=PERIODS[txt]
        day=bot.STORE.panel(cid).get('view_date') or bot.today()
        start,end=gs.period(kind,day)
        def job():
            mode_guard(bot,cid,sid,1)
            rows=gs.report_rows(bot.STORE,cid,start,end)
            title=gs.period_title(start,end,kind)+' · '+auto.scope_for(bot,cid)+' · Отчёт'
            mode_guard(bot,cid,sid,1)
            url=gs.Client().publish(sid,title,rows)
            LAST_REPORT[cid]=(sid,'Все даты' if kind=='all' else fmt_period(start,end),url)
            return url
        _run(bot,cid,job,'Режим 1 · '+('Все даты' if kind=='all' else fmt_period(start,end))+' · отчёт создан.');return True
    return True

def consume(bot,cid,uid,txt):
    """Intercept direct links; a Google spreadsheet ID must never become an amount."""
    if not _access(cid,uid):return False
    state=bot.STORE.state(cid,uid) or {}
    if state.get('action')=='google_people_input' and bot.STORE.panel(cid).get('view_screen')=='google_display2':
        if not re.fullmatch(r'[0-9]{1,5}',txt) or not 1<=int(txt)<=10000:
            bot.render(cid,notice='Введите целое число от 1 до 10000.');return True
        bot.STORE.set_google_display(cid,'google_people',int(txt));bot.STORE.clear_state(cid,uid)
        bot.MEGA.mark_dirty();bot.set_screen(cid,'google_display2');return True
    if state.get('action')=='google_period_input' and bot.STORE.panel(cid).get('view_screen')=='google_mode2':
        try:
            parts=txt.split()
            if len(parts)!=2:raise ValueError()
            def parse(v):
                if '.' in v:
                    d,m,y=map(int,v.split('.'));return date(y,m,d).isoformat()
                return date.fromisoformat(v).isoformat()
            a,b=map(parse,parts)
            if a>b:raise ValueError()
        except ValueError:_notify(bot,cid,'Введите две корректные даты, начало не позже конца.');return True
        select(bot,cid,'custom',a,b);bot.set_screen(cid,'google_mode2');return True
    link_pending=state.get('action')=='google_link' 
    is_link=bool(re.match(r'^https://docs\.google\.com/spreadsheets/',txt,re.I))
    if not link_pending and not is_link:return False
    if not link_pending or bot.STORE.panel(cid).get('view_screen') not in CONNECT_SCREENS:
        _notify(bot,cid,'Для привязки таблицы откройте 📊 Google Excel → 🔗 Подключить Google.');return True
    if bot.system_owner(cid):
        _notify(bot,cid,'Таблица владельца задаётся только в Render.');return True
    try:
        sid=gs.sheet_id(txt)
        if owner_reserved(sid):raise gs.GoogleError('Таблица владельца зарезервирована. Создайте свою.')
        if time.time()-int(state.get('record_revision') or 0)>CONNECT_TTL:raise gs.GoogleError('Код истёк. Нажмите «Подключить Google» снова.')
        code=state.get('record_uid','')
        if not code.startswith('Pereprava-'):raise gs.GoogleError('Начните подключение заново.')
    except gs.GoogleError as exc:_notify(bot,cid,'❌ '+str(exc));return True
    def job():
        gs.Client().verify(sid,code)
        current=bot.STORE.state(cid,uid) or {}
        if current.get('action')!='google_link' or current.get('record_uid')!=code:
            raise gs.GoogleError('Подключение отменено. Привязка не сохранена.')
        # Only this user's setting is changed. No owner/global settings or finance rows.
        bot.tenant_rules(cid).set_setting(cid,KEY,sid);bot.MEGA.mark_dirty()
        bot.STORE.clear_state(cid,uid)
        if bot.STORE.panel(cid).get('view_screen') in CONNECT_SCREENS:bot.set_screen(cid,'google_home')
        return f'https://docs.google.com/spreadsheets/d/{sid}/edit'
    _run(bot,cid,job,'Личная таблица подключена, право редактора подтверждено.');return True
