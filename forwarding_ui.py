"""Lower reply-keyboard UIs for chat pair routing and per-chat finance mode."""
from html import escape
from ui import keyboard, switch_caption, switch_commands, selected_caption, choice_commands

FINANCE_CHOICES={'Учёт и окно':'visible','Краткие остатки':'compact','Учёт без окна':'silent','Учёт выключен':'off'}
PAIR_LABELS={'⏩️ A→Б':'Пересылка A→Б','⏪️ Б→A':'Пересылка Б→A','💰 A→Б':'Финансы A→Б','💰 Б→A':'Финансы Б→A','🔄 Оба направления':'Оба направления'}
PAIR_SWITCHES={caption:(key,on) for key,label in PAIR_LABELS.items() for caption,on in switch_commands(label).items()}
PAIR_PARTIAL='🟡 Оба направления: ЧАСТИЧНО'
PAIR_SWITCHES[PAIR_PARTIAL]=('🔄 Оба направления',True)



def _chat_title(chats,cid):
    return chats.get(int(cid),f'Чат {cid}')


def _choices(items,page,prefix):
    n=max(0,(len(items)-1)//10)
    page=max(0,min(int(page or 0),n))
    rows=[[f'{prefix} {int(x["chat_id"])}'] for x in items[page*10:page*10+10]]
    controls=[]
    if page:controls.append('◀️ Список')
    if page<n:controls.append('Список ▶️')
    if controls:rows.append(controls)
    return rows,page,n


def _chat_picker(markup):
    # Telegram-native group picker, as a genuine ReplyKeyboard button.
    markup['keyboard'].insert(-1,[{'text':'📲 Выбрать группу',
         'request_chat':{'request_id':2655,'chat_is_channel':False,
                         'bot_is_member':True,'request_title':True}}])
    return markup


def discovered_chats(rules,page=0):
    items=[r for r in rules.known_chats() if r.get('chat_type') in ('discovered','historical','inactive')]
    rows,pg,total=_choices(items,page,'👀 Чат')
    txt='👀 <b>Обнаруженные и архивные чаты</b>\n'
    txt+='Чат появится здесь после сообщения, события добавления бота или обнаружения файла базы.\n'
    txt+='Для подключения к пересылке достаточно присутствия бота в группе; OWNER_ID не обязан состоять в ней.\n\n'
    for row in items[pg*10:pg*10+10]:
        state={'discovered':'обнаружен','historical':'только архив','inactive':'бот вышел'}[row['chat_type']]
        txt+=f'• {escape(str(row["title"])[:55])} — <code>{int(row["chat_id"])}</code> ({state})\n'
    if not items:txt+='Пока нет обнаруженных чатов. Используйте 📲 Выбрать группу или добавьте бота в группу.\n'
    rows.append(['➕ Добавить чат по ID'])
    rows.append(['⬅️ К пересылке','🏠 Сегодня'])
    return txt,_chat_picker(keyboard(rows))


def forward_home(rules,*,primary=True):
    pairs=rules.pair_list()
    known=rules.known_chats()
    chats={r['chat_id']:r['title'] for r in known}
    text='🔁 <b>Пересылка</b>\n\nУ каждой пары отдельно настраиваются направления обычных сообщений и финансовый учёт.\n'
    if pairs:
        text+='\n<b>Связанные чаты:</b>\n'
        for a,b in pairs[:15]:text+=f'• {escape(_chat_title(chats,a)[:22])} ↔ {escape(_chat_title(chats,b)[:22])}\n'
    else:text+='\nСвязей пока нет.\n'
    if len(pairs)>15:text+=f'…и ещё {len(pairs)-15}\n'
    registered=sum(1 for c in known if c.get('chat_type') in ('group','supergroup'))
    discovered=sum(1 for c in known if c.get('chat_type') in ('historical','discovered','inactive'))
    text+=f'\n\nПодключено групп: {registered}. Обнаружено, но не подтверждено: {discovered}.\n'
    text+='Если чат отсутствует — нажмите «📲 Выбрать группу» или «🔍 Проверить чаты».\n'
    feedback=getattr(rules,'ui_feedback','')
    if feedback:text+='\n'+escape(feedback[:340])+'\n'
    return text,_chat_picker(keyboard([['➕ Новая связь','📋 Пары чатов'],
        ['💰 Финансы чатов','👀 Обнаруженные чаты'],
        ['➕ Добавить чат по ID','🔍 Проверить чаты'],
        ['🔄 Обновить чаты','🏠 Сегодня']]+([['👤 Доп. владелец']] if primary else [])))


def choose_chat(rules,page=0,source=None,finance=False):
    all_items=rules.known_chats()
    archived=[x for x in all_items if x.get('chat_type') in ('historical','discovered','inactive')]
    # Restored finance files alone do not prove Telegram membership or permit routing.
    items=[x for x in all_items if x.get('chat_type') not in ('historical','discovered','inactive') and rules.registered(x['chat_id'])]
    if source is not None:items=[x for x in items if int(x['chat_id'])!=int(source)]
    prefix='💼 Чат' if finance else ('📥 Чат Б' if source is not None else '📤 Чат А')
    rows,pg,total=_choices(items,page,prefix)
    if finance:text='💰 <b>Финансовые режимы</b>\nВыберите чат, где требуется включить или выключить финансовый учёт.'
    elif source is not None:text=f'📥 <b>Выберите чат Б</b>\nИсточник A: {source}. Связь не будет активирована до выбора режима.'
    else:text='📤 <b>Выберите чат А</b>\nВыберите источник пересылки.'
    text+=f'\nСтраница {pg+1}/{total+1}.\nЧатов доступно: {len(items)}.'
    if archived:
        text+=f'\n⚠️ Архивных чатов без подтверждения доступа: {len(archived)}. Подключите группу через выбор Telegram или по ID.'
    if items:
        text+='\n\n<b>Названия чатов:</b>\n'
        for item in items[pg*10:pg*10+10]:
            text+=f'• {escape(str(item["title"])[:60])} — <code>{int(item["chat_id"])}</code>\n'
    else:
        text+='\n\nГрупп пока нет. Нажмите «📲 Выбрать группу», или добавьте бота в группу и используйте /register.'
    rows.append(['👀 Обнаруженные чаты','➕ Добавить чат по ID'])
    rows.append(['⬅️ К пересылке','🏠 Сегодня'])
    return text,_chat_picker(keyboard(rows))


def pair_list(rules,page=0):
    pairs=rules.pair_list()
    total=max(0,(len(pairs)-1)//8)
    page=max(0,min(int(page or 0),total))
    text='📋 <b>Пары чатов</b>\nНажмите на пару, чтобы изменить направления и финансовую пересылку.\n'
    rows=[]
    chats={int(r['chat_id']):str(r['title']) for r in rules.known_chats()}
    for a,b in pairs[page*8:page*8+8]:
        x,y=(' '.join(_chat_title(chats,k).split()) for k in (a,b))
        text+=f'\n• {escape(x[:70])} ↔ {escape(y[:70])}'
        rows.append([f'🔗 {x[:20]} ↔ {y[:20]} | {a} ↔ {b}'])
    if not pairs:text+='Пока нет связей.'
    nav=[]
    if page:nav.append('◀️ Список')
    if page<total:nav.append('Список ▶️')
    if nav:rows.append(nav)
    rows.append(['➕ Новая связь','⬅️ К пересылке','🏠 Сегодня'])
    return text,keyboard(rows)


def pair_view(rules,a,b,confirm=False):
    ab=rules.get_route(a,b);ba=rules.get_route(b,a)
    label=lambda key,val:switch_caption(PAIR_LABELS[key],val)
    chats={int(r['chat_id']):str(r['title']) for r in rules.known_chats()}
    txt=(f'🔗 <b>Связь чатов</b>\nA: {escape(_chat_title(chats,a)[:70])} · <code>{a}</code>\nБ: {escape(_chat_title(chats,b)[:70])} · <code>{b}</code>\n\n'
         f'Обычная пересылка A→Б: {"ВКЛ" if ab["normal_enabled"] else "ВЫКЛ"}\n'
         f'Обычная пересылка Б→A: {"ВКЛ" if ba["normal_enabled"] else "ВЫКЛ"}\n'
         f'💰 Финансовый учёт A→Б: {"ВКЛ" if ab["finance_enabled"] else "ВЫКЛ"}\n'
         f'💰 Финансовый учёт Б→A: {"ВКЛ" if ba["finance_enabled"] else "ВЫКЛ"}\n\n'
         'Финансовая галочка включает учёт только распознанных операций в получателе.\n'
         'Обычная пересылка копирует другие сообщения независимо от финансов.')
    if confirm:
        return txt+'\n\n⚠️ <b>Удалить оба направления связи?</b>',keyboard([
            ['✅ Подтвердить удаление связи','❌ Отмена удаления связи'],['⬅️ К пересылке']])
    rows=[[label('⏩️ A→Б',ab['normal_enabled']),label('⏪️ Б→A',ba['normal_enabled'])],
          [PAIR_PARTIAL if bool(ab['normal_enabled'])!=bool(ba['normal_enabled']) else label('🔄 Оба направления',ab['normal_enabled'] and ba['normal_enabled'])],
          [label('💰 A→Б',ab['finance_enabled']),label('💰 Б→A',ba['finance_enabled'])],
          ['🔧 Повторить ошибки A→Б','🔧 Повторить ошибки Б→A'],
          ['🗑 Удалить связь'],['📋 Пары чатов','⬅️ К пересылке','🏠 Сегодня']]
    return txt,keyboard(rows)


def register_chat_view(rules):
    feedback=getattr(rules,'ui_feedback','')
    text=('➕ <b>Регистрация группы по ID</b>\n\n'
          'Отправьте числовой ID группы Telegram, например <code>-1001234567890</code>.\n'
          'Бот проверит через Telegram, что он действительно состоит в этой группе.\n'
          'Можно также написать /register в самой группе от имени владельца.')
    if feedback:text+='\n\n'+escape(feedback[:340])
    return text,_chat_picker(keyboard([['⬅️ К пересылке','🏠 Сегодня']]))


def finance_detail(rules,cid):
    mode=rules.finance_mode(cid)
    modes={'off':'выключено','visible':'учёт + окно',
           'compact':'краткие остатки','silent':'учёт без окна'}
    mode_title=modes.get(mode,'неизвестный режим ('+str(mode)[:24]+')')
    return (f'💰 <b>Финансы чата</b> <code>{cid}</code>\n\n'
            f'Текущий режим: <b>{escape(mode_title)}</b>\n\n'
            'Этот режим управляет локальным распознаванием денег в чате. '\
            'Финансовая пересылка в этот чат настраивается отдельно в парах A/Б.',
            keyboard([[selected_caption(label,mode==FINANCE_CHOICES[label]) for label in ('Учёт и окно','Краткие остатки')],
                      [selected_caption(label,mode==FINANCE_CHOICES[label]) for label in ('Учёт без окна','Учёт выключен')],
                      ['📣 Показать окно в чате'],
                      ['💰 Финансы чатов','🔁 Пересылка','🏠 Сегодня']]))
