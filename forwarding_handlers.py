"""Tenant-scoped ReplyKeyboard navigation for forwarding and chat finance modes."""
import re
import threading
import forwarding_ui

SCREENS={'forward_home','forward_sources','forward_targets','forward_pairs',
         'forward_pair','forward_confirm','finance_chats','finance_chat','forward_register',
         'forward_discovered','forward_owner'}

COMMANDS={'🔁 Пересылка','/forward','⬅️ К пересылке','💰 Финансы чатов',
          '/finchats','🔄 Обновить чаты','➕ Новая связь','📋 Пары чатов','◀️ Список',
          'Список ▶️','✅ Учёт и окно','🧮 Краткие остатки','🔕 Учёт без окна','⛔ Учёт выключен',
          '📣 Показать окно в чате',
          '🗑 Удалить связь','✅ Подтвердить удаление связи',
          '❌ Отмена удаления связи','➕ Добавить чат по ID','/addchat','🔧 Повторить ошибки A→Б',
          '🔧 Повторить ошибки Б→A','👀 Обнаруженные чаты',
          '📲 Выбрать группу','🔍 Проверить чаты','👤 Доп. владелец','🗑 Отключить доп. владельца'}

FINANCE_BUTTONS={**forwarding_ui.choice_commands(forwarding_ui.FINANCE_CHOICES),'✅ Учёт и окно':'visible','🧮 Краткие остатки':'compact','🔕 Учёт без окна':'silent','⛔ Учёт выключен':'off'}

def is_forward_caption(txt):
    return txt in FINANCE_BUTTONS or txt in forwarding_ui.PAIR_SWITCHES or txt in COMMANDS or bool(re.fullmatch(
        r'(?:📤 Чат А |📥 Чат Б |💼 Чат |👀 Чат )-?\d+|🔗 (?:.* \| )?-?\d+ ↔ -?\d+|(?:✅|⬜) (?:⏩️ A→Б|⏪️ Б→A|💰 A→Б|💰 Б→A|🔄 Оба направления)',txt))


def render_forward(rules,panel,*,primary=True):
    screen=panel.get('view_screen')
    page=int(panel.get('fwd_page') or 0)
    a=panel.get('fwd_source');b=panel.get('fwd_target')
    if screen=='forward_home':return forwarding_ui.forward_home(rules,primary=primary)
    if screen=='forward_owner' and primary:
        current=rules.get_setting(rules.owner_id,'additional_owner_id','0')
        return ('👤 <b>Дополнительный системный владелец</b>\n\nID: '+(current if current!='0' else 'не установлен')+'\nВведите числовой Telegram ID второго аккаунта. Он получает системные права и доступ ко всем бизнес-модулям. Оба владельца могут изменить или отключить дополнительный аккаунт. Основной OWNER_ID остаётся неизменным.',forwarding_ui.keyboard([['🗑 Отключить доп. владельца'],['⬅️ К пересылке','🏠 Сегодня']]))
    if screen=='forward_sources':return forwarding_ui.choose_chat(rules,page)
    if screen=='forward_targets':return forwarding_ui.choose_chat(rules,page,source=a)
    if screen=='forward_pairs':return forwarding_ui.pair_list(rules,page)
    if screen=='forward_pair':return forwarding_ui.pair_view(rules,a,b)
    if screen=='forward_confirm':return forwarding_ui.pair_view(rules,a,b,True)
    if screen=='finance_chats':return forwarding_ui.choose_chat(rules,page,finance=True)
    if screen=='finance_chat':return forwarding_ui.finance_detail(rules,a)
    if screen=='forward_register':return forwarding_ui.register_chat_view(rules)
    if screen=='forward_discovered':return forwarding_ui.discovered_chats(rules,page)
    raise ValueError('Unknown forwarding screen')


def _register_by_id(bot,owner_chat_id,raw_id):
    '''Tenant registration; admin checks only when explicitly requested.'''
    rules=bot.system_routes()
    if not re.fullmatch(r'-?\d{5,20}',raw_id.strip()):
        rules.ui_feedback='❌ Нужен числовой ID группы, например -1001234567890.'
        bot.render(owner_chat_id,force_keyboard=True)
        return True
    chat_id=int(raw_id.strip())
    try:
        chat=bot.TG.call('getChat',{'chat_id':chat_id},timeout=8)
        if not isinstance(chat,dict) or int(chat.get('id') or 0)!=chat_id:
            raise ValueError('Идентификатор чата не подтверждён')
        if chat.get('type') not in ('group','supergroup'):
            raise ValueError('Поддерживается регистрация групп и супергрупп')
        myself=bot.TG.call('getMe',timeout=8)
        if not isinstance(myself,dict) or not myself.get('id'):
            raise ValueError('Не удалось установить ID бота')
        member=bot.TG.call('getChatMember',{'chat_id':chat_id,'user_id':int(myself['id'])},timeout=8)
        status=(member or {}).get('status') if isinstance(member,dict) else None
        permitted=status in ('creator','administrator','member') or (status=='restricted' and member.get('is_member'))
        if not permitted:
            raise ValueError('Бот не состоит в группе или не имеет доступа')
        # System owner does NOT need to be a member/admin of this group.
        # This only registers a Telegram-verified chat in the routing catalogue.
        title=str(chat.get('title') or chat_id)
        rules.catalog_seen(chat_id,title,chat['type'])
        bot.MEGA.mark_dirty()
        rules.ui_feedback=f'✅ Группа «{title[:70]}» ({chat_id}) зарегистрирована. Теперь настройте связь A↔Б.'
        bot.set_screen(owner_chat_id,'forward_home',fwd_page=0)
    except Exception as exc:
        # Never expose Telegram token/remote exception strings in chat UI.
        rules.ui_feedback='❌ Регистрация не выполнена ('+type(exc).__name__+'). Убедитесь, что бот добавлен в группу, ID верен и у бота есть доступ.'
        bot.render(owner_chat_id,force_keyboard=True)
    return True


def _verify_known_in_background(bot,owner_chat_id):
    """Explicit owner-triggered recovery scan, NEVER the Telegram hot path."""
    rules=bot.system_routes()
    candidates=[x for x in rules.known_chats()
                if x['chat_type']!='private'][:80]
    ok=missing=0
    try:
        me=bot.TG.call('getMe',timeout=5)
        bot_id=int(me['id'])
    except Exception:
        rules.ui_feedback='❌ Не удалось проверить ID бота через Telegram.'
        try:bot.render(owner_chat_id,force_keyboard=True)
        except Exception:pass
        return
    for info in candidates:
        cid=int(info['chat_id'])
        try:
            # getChat proves bot access, getChatMember verifies owner's membership.
            chat=bot.TG.call('getChat',{'chat_id':cid},timeout=5)
            if not isinstance(chat,dict) or chat.get('type') not in ('group','supergroup'):
                missing+=1;continue
            self_member=bot.TG.call('getChatMember',{'chat_id':cid,'user_id':bot_id},timeout=5)
            self_status=self_member.get('status') if isinstance(self_member,dict) else None
            self_active=self_status in ('creator','administrator','member') or (
                self_status=='restricted' and self_member.get('is_member'))
            if not self_active:
                if rules.suspend(cid):bot.MEGA.mark_dirty()
                missing+=1;continue
            # Only verify the bot; OWNER_ID is deliberately not required in the group.
            if rules.catalog_seen(cid,chat.get('title') or info['title'],chat['type']):
                bot.MEGA.mark_dirty()
            ok+=1
        except Exception:
            missing+=1
    rules.refresh_historical()
    rules.ui_feedback=f'🔎 Проверены доступные чаты: {ok}; недоступны или не подтверждены: {missing}. Telegram не предоставляет полный список всех групп.'
    try:bot.render(owner_chat_id,force_keyboard=True)
    except Exception:pass


def handle_chat_shared(bot,msg):
    """Telegram-native group selection from ReplyKeyboard.request_chat."""
    chat=msg.get('chat') or {};data=msg.get('chat_shared') or {}
    uid=int((msg.get('from') or {}).get('id') or 0)
    if uid<=0 or not bot.forwarding_owner(uid) or int(chat.get('id') or 0)!=uid or chat.get('type')!='private':return False
    if int(data.get('request_id') or 0)!=2655:return False
    screen=bot.STORE.panel(uid).get('view_screen')
    if screen not in SCREENS:return True
    return _register_by_id(bot,uid,str(data.get('chat_id') or ''))


def handle_forward_menu(bot,cid,uid,txt):
    if int(cid)!=int(uid) or not bot.forwarding_owner(uid):return False
    rules=bot.system_routes()
    primary=bot.system_owner(uid)
    if txt=='👤 Доп. владелец':
        if primary:bot.set_screen(cid,'forward_owner')
        return True
    if txt=='🗑 Отключить доп. владельца':
        if primary and bot.STORE.panel(cid).get('view_screen')=='forward_owner':
            bot.change_additional_owner(0);bot.MEGA.mark_dirty();bot.set_screen(cid,'forward_owner' if bot.system_owner(uid) else 'day')
        return True
    if txt and not txt.startswith('/') and bot.STORE.panel(cid).get('view_screen')=='forward_owner' and not is_forward_caption(txt) and txt not in ('🏠 Сегодня','🧭 Режимы','⚙️ Настройки','🎛 Интерфейс'):
        if not primary:return True
        if not re.fullmatch(r'[1-9][0-9]{0,15}',txt) or not 0<int(txt)<2**52 or int(txt)==int(bot.OWNER_ID):
            bot.render(cid,notice='Введите действительный Telegram ID другого аккаунта.');return True
        bot.change_additional_owner(int(txt));bot.MEGA.mark_dirty();bot.set_screen(cid,'forward_owner' if bot.system_owner(uid) else 'day');return True
    # The registration prompt intentionally consumes a numeric chat ID BEFORE
    # financial parsing; it must never create a financial transaction.
    if txt.startswith('/addchat') and (txt=='/addchat' or txt.startswith('/addchat ')):
        if int(cid)!=int(uid):return False
        rules.ui_feedback=''
        if txt=='/addchat':
            bot.set_screen(cid,'forward_register')
            return True
        if bot.STORE.panel(cid).get('view_screen')!='forward_register':
            bot.STORE.update_panel(cid,view_screen='forward_register')
        return _register_by_id(bot,cid,txt[len('/addchat '):].strip())
    if not is_forward_caption(txt):
        if int(cid)==int(uid) and bot.STORE.panel(cid).get('view_screen')=='forward_register':
            return _register_by_id(bot,cid,txt)
        return False
    # Only actual forwarding button captions reach this UI lookup.
    panel=bot.STORE.panel(cid)
    screen=panel.get('view_screen')
    p=panel if screen in SCREENS else None
    s=screen or ''
    if txt=='📲 Выбрать группу':
        # Telegram handles the OS-native chat picker; no extra SQL/HTTP.
        return True
    if txt=='👀 Обнаруженные чаты':
        bot.set_screen(cid,'forward_discovered',fwd_page=0)
        return True
    if txt=='🔍 Проверить чаты':
        rules.ui_feedback='⏳ Проверка известных групп через Telegram запущена в фоне.'
        bot.render(cid,force_keyboard=True)
        threading.Thread(target=_verify_known_in_background,args=(bot,cid),daemon=True,
                         name='chat-registry-probe').start()
        return True
    if txt=='➕ Добавить чат по ID':
        if int(cid)!=int(uid):return True
        rules.ui_feedback=''
        bot.set_screen(cid,'forward_register')
        return True
    if txt=='🔄 Обновить чаты' and s in SCREENS:
        rules.refresh_historical()  # Discover known local history/routes first.
        rules.ui_feedback='⏳ Проверяю известные группы через Telegram; личные чаты появляются по /start.'
        bot.set_screen(cid,'forward_home',fwd_page=0)
        threading.Thread(target=_verify_known_in_background,args=(bot,cid),daemon=True,
                         name='chat-registry-refresh').start()
        return True
    if txt in ('🔁 Пересылка','/forward','⬅️ К пересылке'):
        rules.ui_feedback=''
        bot.set_screen(cid,'forward_home',fwd_source=None,fwd_target=None,fwd_page=0)
        return True
    if txt in ('💰 Финансы чатов','/finchats'):
        bot.set_screen(cid,'finance_chats',fwd_source=None,fwd_target=None,fwd_page=0)
        return True
    if txt=='➕ Новая связь' and s in SCREENS:
        bot.set_screen(cid,'forward_sources',fwd_source=None,fwd_target=None,fwd_page=0)
        return True
    if txt=='📋 Пары чатов' and s in SCREENS:
        bot.set_screen(cid,'forward_pairs',fwd_page=0)
        return True
    if s not in SCREENS:return False
    if txt in ('◀️ Список','Список ▶️') and s in ('forward_sources','forward_targets','forward_pairs','finance_chats','forward_discovered'):
        bot.set_screen(cid,s,fwd_page=max(0,(p.get('fwd_page') or 0)+(-1 if txt=='◀️ Список' else 1)))
        return True
    m=re.fullmatch(r'👀 Чат (-?\d+)',txt)
    if m and s=='forward_discovered':
        return _register_by_id(bot,cid,m.group(1))
    m=re.fullmatch(r'📤 Чат А (-?\d+)',txt)
    if m and s=='forward_sources':
        src=bot.business_id(int(m.group(1)))
        if rules.registered(src):
            bot.set_screen(cid,'forward_targets',fwd_source=src,fwd_page=0)
        return True
    m=re.fullmatch(r'📥 Чат Б (-?\d+)',txt)
    if m and s=='forward_targets':
        dst=bot.business_id(int(m.group(1)))
        if dst!=p.get('fwd_source') and rules.registered(dst):
            bot.set_screen(cid,'forward_pair',fwd_target=dst)
        return True
    m=re.fullmatch(r'🔗 (?:.* \| )?(-?\d+) ↔ (-?\d+)',txt,re.S)
    if m and s=='forward_pairs':
        a,b=map(int,m.groups())
        if (a,b) in rules.pair_list():
            if a!=bot.business_id(a) or b!=bot.business_id(b):
                bot.render(cid,notice='Личная связь доп. владельца приостановлена в общем контуре.');return True
            bot.set_screen(cid,'forward_pair',fwd_source=a,fwd_target=b)
        return True
    m=re.fullmatch(r'💼 Чат (-?\d+)',txt)
    if m and s=='finance_chats':
        a=bot.business_id(int(m.group(1)))
        if rules.registered(a):
            bot.set_screen(cid,'finance_chat',fwd_source=a)
        return True
    if s=='finance_chat' and p and p.get('fwd_source') and not rules.registered(p['fwd_source']):return True
    if s=='finance_chat' and txt=='📣 Показать окно в чате':
        target=int(p['fwd_source'])
        # Panel refresh on demand, no modification of foreign personal finance rows.
        bot.STORE.update_panel(target,view_screen='day',view_date=bot.today())
        bot.render(target,force_keyboard=True)
        bot.render(cid,force_keyboard=True)
        return True
    if s=='finance_chat' and txt in FINANCE_BUTTONS:
        mode=FINANCE_BUTTONS[txt]
        target=int(p['fwd_source'])
        rules.set_setting(target,'finance_mode',mode)
        finance_rules=bot.chat_rules(target)
        if finance_rules is not None and finance_rules is not rules:
            finance_rules.mode_cache.pop(target,None)
        bot.MEGA.mark_dirty()
        bot.render(cid,force_keyboard=True)
        return True
    if s=='forward_pair' and p and p.get('fwd_source') and p.get('fwd_target'):
        if not rules.registered(p['fwd_source']) or not rules.registered(p['fwd_target']):return True
        a,b=int(p['fwd_source']),int(p['fwd_target'])
        if a!=bot.business_id(a) or b!=bot.business_id(b):
            bot.set_screen(cid,'forward_home',fwd_source=None,fwd_target=None);return True
        if txt in ('🔧 Повторить ошибки A→Б','🔧 Повторить ошибки Б→A'):
            source,target=(a,b) if txt.endswith('A→Б') else (b,a)
            count=bot.chat_engine(source).retry_errors(source,dst=target)
            bot.render(cid,force_keyboard=True,notice=f'Повторная отправка {source}: {count}')
            return True
        target_state=None
        if txt in forwarding_ui.PAIR_SWITCHES:
            t,target_state=forwarding_ui.PAIR_SWITCHES[txt]
        else:t=re.sub(r'^(?:✅|⬜) ', '', txt)
        if t in ('⏩️ A→Б','⏪️ Б→A','💰 A→Б','💰 Б→A','🔄 Оба направления'):
            if t=='🔄 Оба направления':
                active=bool(rules.get_route(a,b)['normal_enabled'] and rules.get_route(b,a)['normal_enabled'])
                desired=not active if target_state is None else target_state
                rules.set_route(a,b,'normal',desired)
                rules.set_route(b,a,'normal',desired)
            else:
                src,dst=(a,b) if t.endswith('A→Б') else (b,a)
                kind='finance' if t.startswith('💰') else 'normal'
                col=kind+'_enabled'
                active=bool(rules.get_route(src,dst)[col])
                rules.set_route(src,dst,kind,not active if target_state is None else target_state)
            bot.MEGA.mark_dirty()
            bot.render(cid,force_keyboard=True)
            return True
        if txt=='🗑 Удалить связь':
            bot.set_screen(cid,'forward_confirm')
            return True
    if s=='forward_confirm':
        if not p or not rules.registered(p.get('fwd_source') or 0) or not rules.registered(p.get('fwd_target') or 0):return True
        if any(int(p[k])!=bot.business_id(p[k]) for k in ('fwd_source','fwd_target')):
            bot.set_screen(cid,'forward_home',fwd_source=None,fwd_target=None);return True
        if txt=='✅ Подтвердить удаление связи':
            rules.clear_pair(p['fwd_source'],p['fwd_target'])
            bot.MEGA.mark_dirty()
            bot.set_screen(cid,'forward_home',fwd_source=None,fwd_target=None)
            return True
        if txt=='❌ Отмена удаления связи':
            bot.set_screen(cid,'forward_pair')
            return True
    return False
