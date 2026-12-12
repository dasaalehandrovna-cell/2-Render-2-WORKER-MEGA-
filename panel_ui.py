"""Combined reply panels and edit-first inline panels per chat.

Independent generations: no pending render or network wait between generations.
An overlapping publication normally uses a new message. Stable operation
panels edit in place and reconcile a stale edit after concurrent I/O settles. The short per-chat metadata guard covers only generation
and local pointer commits, not network I/O or financial processing.
"""
import hashlib
import random
import threading
import time
from itertools import count
from dataclasses import dataclass, field, replace


# Original short reflections, not attributed quotations.
KEYBOARD_PHRASES = tuple("""Помни себя|Будь здесь|Наблюдай себя|Внутренняя тишина|Живое внимание|Ясность сознания|Дыши осознанно|Смотри глубже|Не спи|Пробуждайся
Сознательное усилие|Внутренняя работа|Помни главное|Присутствуй сейчас|Видь ясно|Будь внимателен|Познай себя|Осознай мгновение|Слушай тишину|Оставайся собой
Действуй осознанно|Собери внимание|Наблюдай мысли|Помни цель|Внутренний свидетель|Увидь привычки|Не отождествляйся|Сознательный выбор|Внимание внутрь|Бодрствуй душой
Люби бескорыстно|Действуй без привязанности|Служи с любовью|Сохраняй равновесие|Доверяй жизни|Чистое намерение|Ищи истину|Дари добро|Внутренняя свобода|Прими настоящее
Мир в сердце|Тихая радость|Душа свободна|Любовь без условий|Отпусти ожидания|Покой ума|Сила сострадания|Следуй совести|Свет внутри|Достойный поступок
Будь искренним|Действуй честно|Сохраняй достоинство|Живи полно|Прими себя|Открой сердце|Улыбнись жизни|Почувствуй жизнь|Отпусти страх|Радуйся простому
Свобода от иллюзий|Смотри без оценок|Будь свидетелем|Наблюдай молча|Позволь быть|Живи настоящим|Медитация в действии|Простота бытия|Тишина говорит|Слушай сердцем
Не цепляйся|Доверься тишине|Будь целостным|Мягкость сильнее|Сохраняй ясность|Встречай мгновение|Цени дыхание|Ум успокаивается|Простое присутствие|Чувствуй глубже
Путь внутрь|Тепло сердца|Равновесие души|Внимание к жизни|Осознанная любовь|Внутренний мир|Свобода выбора|Покой внутри|Сила терпения|Живое сердце
Благодари жизнь|Дари внимание|Не торопись|Уважай путь|Принимай перемены|Учись слушать|Будь открытым|Сохраняй доброту|Меньше суеты|Больше ясности
Всё проходит|И это пройдёт|Увидь красоту|Будь благодарен|Цени простоту|Сохраняй спокойствие|Дыши свободно|Найди опору|Свет сознания|Чистота сердца
Осознай действие|Внимание без напряжения|Делай с любовью|Помни о вечном|Дари без ожиданий|Путь служения|Мудрость сердца|Действуй без страха|Отпусти контроль|Сохрани мир
Пробуждение начинается внутри|Внимание без осуждения|Слушай себя|Наблюдай дыхание|Не теряй себя|Будь живым|Внутренняя честность|Встречай себя|Помни о душе|Выбирай осознанность
Доброта в действии|Любовь освобождает|Тишина исцеляет|Мир начинается внутри|Жизнь здесь|Смирение без слабости|Ясное намерение|Открытое сердце|Сострадай себе|Уважай других
Терпение и внимание|Пусть ум отдыхает|Почувствуй покой|Увидь единство|Живи без масок|Путь истины|Дыши и наблюдай|Осознай чувства|Мягкое внимание|Прими неизвестное
Наблюдай реакции|Замечай автоматизм|Внутреннее усилие|Помни намерение|Пробуди внимание|Сохраняй присутствие|Действуй из ясности|Сознательная жизнь|Будь в моменте|Увидь себя
Не спорь мысленно|Сохрани человечность|Покой без условий|Радость бытия|Внутреннее достоинство|Живи благодарно|Выбирай добро|Дари тепло|Ищи гармонию|Свет в сердце
Тишина ума|Осознанное дыхание|Свобода внутри|Уважай жизнь|Прими несовершенство|Будь честен|Взгляни внутрь|Почувствуй настоящее|Отпусти лишнее|Живи проще
Мудрость в простоте|Доверие и любовь|Слушай внимательно|Наблюдай без борьбы|Позволь тишине|Оставайся в равновесии|Дари радость|Цени присутствие|Учись любить|Будь безмятежен
Внутреннее пробуждение|Не забывай себя|Светлое намерение|Внимание к сердцу|Свобода от страха|Живи сознательно|Сохрани ясный ум|Путь осознанности|Любовь и тишина|Мир твоему сердцу""".replace("\n","|").split("|"))


@dataclass
class _State:
    mutex: object = field(default_factory=threading.Lock)
    generation: int = 0
    touched: float = field(default_factory=time.monotonic)
    inflight: set = field(default_factory=set)
    overlap: bool = False
    stale_edit_ids: set = field(default_factory=set)
    stale_edit: object = None
    commit: object = None
    finish_dock: object = None
    retiring_docks: set = field(default_factory=set)
    panel_id: object = None
    text_key: object = None
    inline: object = None
    dock_id: object = None
    dock: object = None
    refresh: bool = False
    registered: object = None
    quiet_timer: object = None
    phrase: object = None
    dock_neutral: bool = False
    verified_at: float = 0.0


def append_phrase(text,state,enabled,preserve=False):
    if not enabled:return text
    choices=KEYBOARD_PHRASES
    phrase=state.phrase if preserve and state.phrase else random.choice(choices)
    if not preserve and phrase==state.phrase:phrase=choices[(choices.index(phrase)+1)%len(choices)]
    footer='\n\n<i>'+phrase+'</i>'
    # Do not split HTML or overflow Telegram's text limit.
    if len((text+footer).encode('utf-16-le'))//2>4096:return text
    state.phrase=phrase
    return text+footer


class PanelUI:
    def __init__(self):
        self.states = {}
        self._generations=count(1)
        self._last_sweep=0.0

    def _state(self, store, cid):
        # CPython dict.setdefault is atomic. No global lock or shared network lane.
        key=(store,int(cid))
        state=self.states.get(key)
        state=state if state is not None else self.states.setdefault(key,_State())
        state.touched=time.monotonic();return state

    def prune(self,now=None):
        now=time.monotonic() if now is None else now
        if now-self._last_sweep<60:return
        self._last_sweep=now
        for key,s in list(self.states.items()):
            if now-s.touched<1800 or s.inflight or s.quiet_timer or s.retiring_docks:continue
            # Do not wait on active UI work; old generation IDs never repeat.
            if s.mutex.acquire(blocking=False):
                try:
                    if self.states.get(key) is s and now-s.touched>=1800 and not (s.inflight or s.quiet_timer or s.retiring_docks):self.states.pop(key,None)
                finally:s.mutex.release()

    def begin(self, store, cid):
        self.prune()
        s = self._state(store, cid)
        with s.mutex:
            if s.quiet_timer is not None:
                s.quiet_timer.cancel()
                s.quiet_timer = None
            s.generation = next(self._generations)
            return s.generation

    def current(self, store, cid, generation):
        return self._state(store,cid).generation==generation

    def after_quiet(self, store, cid, generation, seconds, callback):
        """One cancelable UI timer per chat; no financial work is deferred."""
        s = self._state(store, cid)
        def fire():
            with s.mutex:
                if s.quiet_timer is not timer or s.generation != generation:
                    return
                s.quiet_timer = None
                s.generation = next(self._generations)
                current = s.generation
            callback(current)
        with s.mutex:
            if s.generation != generation:
                return
            if s.quiet_timer is not None:
                s.quiet_timer.cancel()
            timer = threading.Timer(seconds, fire)
            timer.daemon = True
            s.quiet_timer = timer
        timer.start()

    def refresh(self, store, cid):
        s = self._state(store, cid)
        with s.mutex:
            s.refresh = True

    def visible(self, store, cid, mid, callback, *, actual=None, strict=False):
        s = self._state(store, cid)
        # A cold start has no confirmed Telegram markup. Existing message-ID and
        # caption checks in the router still apply until the first render.
        if s.panel_id != mid or s.inline is None:
            return not strict or any(b.get('callback_data')==callback for row in (actual or {}).get('inline_keyboard',[]) for b in row)
        return any(b.get('callback_data') == callback
                   for row in s.inline.get('inline_keyboard', []) for b in row)

    def submit(self, store, cid, generation, apply, *, reconcile=None):
        shared=self._state(store,cid)
        with shared.mutex:
            if generation!=shared.generation:return shared.panel_id
            local=replace(shared,overlap=bool(shared.inflight))
            shared.inflight.add(generation)
            shared.refresh=False
        def commit(fn):
            # Generation check and UI-pointer CAS are local only, never Telegram I/O.
            with shared.mutex:
                if shared.generation!=generation:return False
                return fn()
        def finish_dock(mid,ok):
            with shared.mutex:
                shared.retiring_docks.discard(mid)
                if ok and store.swap_keyboard_message(cid,mid,None):
                    if shared.dock_id==mid:shared.dock_id=None
                    if local.dock_id==mid:local.dock_id=None
        def stale_edit(mid):
            with shared.mutex:shared.stale_edit_ids.add(mid)
        local.stale_edit=stale_edit
        local.commit=commit
        local.finish_dock=finish_dock
        try:
            result=apply(local,local.refresh)
            with shared.mutex:
                if shared.generation==generation:
                    for key in ('panel_id','text_key','inline','dock_id','dock','registered','phrase','dock_neutral','verified_at'):
                        setattr(shared,key,getattr(local,key))
            return result
        except BaseException:
            with shared.mutex:
                if shared.generation==generation:shared.refresh=True
            raise
        finally:
            repair_ids=()
            with shared.mutex:
                shared.inflight.discard(generation)
                if not shared.inflight and shared.stale_edit_ids:
                    repair_ids=tuple(shared.stale_edit_ids)
                    shared.stale_edit_ids.clear()
            if reconcile and repair_ids:
                # No waiting or queued render. Only repair a late edit of the
                # still-current message once the concurrent requests finish.
                mid=store.panel(cid).get('message_id')
                if mid in repair_ids:reconcile(mid)

    @staticmethod
    def write(store, cid, state, text, dock, inline, actions, call, safe_call,
              telegram_error, log, refresh=False, dock_text=None, *, hide_dock=True, bump=False, on_published=None, panel=None, is_current=lambda:True, retire=None,skip_unchanged=False,reuse_recent=False):
        """Keep the reply keyboard separate from the editable information panel.
        Cache only acknowledged Telegram state.
        """
        if not is_current():return state.panel_id
        if panel is None or state.overlap:panel = store.panel(cid)
        if retire is None:
            def retire(method,params,on_done=None):
                result=safe_call(method,params)
                if on_done is not None:on_done(bool(result))
                return result
        commit=state.commit or (lambda fn: fn() if is_current() else False)
        mid = panel.get('message_id')
        dock_mid = panel.get('inline_message_id')
        if dock and 'keyboard' in dock:
            mode = panel.get('keyboard_mode','manual')
            dock = {**dock, 'is_persistent': mode == 'persistent', 'one_time_keyboard': mode == 'auto'}
        # A one-time reply keyboard is consumed on the client after a tap.
        # An acknowledged markup is not proof that it is still visible. Re-arm
        # on the next render, even when its rows are unchanged. Keep the new
        # carrier alive until replacement; deleting it can hide the keyboard.
        auto_dock = bool(dock and dock.get('one_time_keyboard'))
        if auto_dock:
            hide_dock = False
        garbage = set()
        published = False
        if state.panel_id != mid or refresh:
            state.text_key = None
            state.verified_at = 0.0
            state.inline = None
            state.registered = None
        if state.dock_id != dock_mid or refresh:
            state.dock = None
        state.panel_id = mid
        state.dock_id = dock_mid
        text_key = hashlib.sha256(text.encode('utf-8')).digest()

        def send(body, markup):
            params = {'chat_id': cid, 'text': body, 'parse_mode': 'HTML',
                      'disable_web_page_preview': True}
            if markup is not None:
                params['reply_markup'] = markup
            sent = safe_call('sendMessage', params)
            new = sent.get('message_id') if isinstance(sent, dict) else None
            return int(new) if new else None

        try:
            # In new-window mode there is no need for an editable second message.
            # One reply-keyboard message carries both the content and its footer.
            if panel.get('window_mode')=='new' and bump and dock and not hide_dock and not (inline or {}).get('inline_keyboard'):
                new=send(text,dock)
                if not new:return mid
                if not commit(lambda:store.swap_panel_message(cid,mid,new,keyboard_id=new)):
                    garbage.add(new);return store.panel(cid).get('message_id')
                state.panel_id=state.dock_id=new
                state.text_key,state.inline,state.dock=text_key,inline,dock
                state.dock_neutral=False
                garbage.update(old for old in (mid,dock_mid) if old and old!=new)
                published=True
                return new
            # ReplyKeyboardMarkup cannot be edited by Telegram. A separate
            # persistent keyboard allows editing the actual information window.
            def replace_dock():
                previous = state.dock_id
                new_dock = send(dock_text or '⌨️', dock)
                if not new_dock:
                    state.dock = None
                    return False
                if not commit(lambda:store.swap_keyboard_message(cid,previous,new_dock) or (previous is not None and store.swap_keyboard_message(cid,None,new_dock))):
                    garbage.add(new_dock);return False
                state.dock_id, state.dock = new_dock, dock
                state.dock_neutral = True
                if previous and previous != mid and previous != new_dock:
                    garbage.add(previous)
                return True

            dock_replaced = False
            if dock and (auto_dock or state.dock != dock or not state.dock_neutral or (dock_mid is not None and dock_mid == mid) or (not hide_dock and (not dock_mid or dock_mid in state.retiring_docks))):
                if not replace_dock():
                    return mid
                dock_replaced = True
            if not is_current():return mid
            if actions is not None:
                registration = tuple(actions)
                if state.registered != registration:
                    if not commit(lambda:(store.hybrid_register(cid,actions),True)[1]):return mid
                    state.registered = registration
            text_changed = state.text_key != text_key
            inline_changed = state.inline != inline
            # A previously combined message is not editable; skip the doomed
            # edit call and replace it directly with the inline panel.
            editable = bool(mid and mid != dock_mid and not bump)
            # An unchanged render is still an existence check. A cached ID
            # alone is not evidence of a live Telegram message.
            if editable and (skip_unchanged or (reuse_recent and not auto_dock and not dock_replaced and time.monotonic()-state.verified_at<2)) and not text_changed and not inline_changed and not refresh and not state.overlap:
                published=True
                return mid
            if editable:
                params = {'chat_id': cid, 'message_id': mid}
                if text_changed or not inline_changed:
                    method = 'editMessageText'
                    params.update(text=text, parse_mode='HTML', disable_web_page_preview=True)
                    if inline is not None or state.inline is not None:
                        params['reply_markup'] = inline or {'inline_keyboard': []}
                else:
                    method = 'editMessageReplyMarkup'
                    params['reply_markup'] = inline or {'inline_keyboard': []}
                try:
                    call(method, params)
                except telegram_error as exc:
                    reason = str(exc).lower()
                    if getattr(exc, 'code', 0) == 400 and 'message is not modified' in reason:
                        pass
                    elif getattr(exc, 'code', 0) == 400 and any(e in reason for e in (
                            'message to edit not found', 'message not found',
                            'message_id_invalid', 'message id is invalid',
                            'message identifier is not specified')):
                        # The remote message is definitively gone. Invalidate
                        # the persisted pointer before sending so a failed send
                        # cannot leave a dead ID for the next render to edit.
                        if not commit(lambda:store.swap_panel_message(cid,mid,None)):
                            state.text_key = state.inline = None
                            return store.panel(cid).get('message_id')
                        mid = state.panel_id = None
                        state.text_key = state.inline = None
                        editable = False
                        # The user may have deleted the bottom-keyboard carrier
                        # too. Reinstall it once on recovery, not on normal edits.
                        if dock and not dock_replaced and not replace_dock():
                            return None
                    elif getattr(exc, 'code', 0) == 400 and any(e in reason for e in (
                            "can't be edited", 'cannot be edited', 'message_edit_time_expired')):
                        editable = False
                        state.text_key = state.inline = None
                    else:
                        log.warning('Panel edit failed chat=%s (%s)', cid, type(exc).__name__)
                        state.text_key = state.inline = None
                        return mid
                if editable:
                    if not is_current():
                        if state.stale_edit:state.stale_edit(mid)
                        return mid
                    state.text_key, state.inline = text_key, inline
                    state.verified_at=time.monotonic()
                    published = True
                    return mid
            if not is_current():return mid
            new = send(text, inline)
            if not new:
                return mid
            if not commit(lambda:store.swap_panel_message(cid,mid,new)):
                garbage.add(new)
                state.text_key = state.inline = None
                return store.panel(cid).get('message_id')
            state.panel_id = new
            state.text_key, state.inline = text_key, inline
            state.verified_at=time.monotonic()
            published = True
            if mid and mid != new and mid != state.dock_id:
                garbage.add(mid)
            return new
        finally:
            # The old keyboard message is removed only after a replacement
            # keyboard was acknowledged. Never delete the current panel/dock.
            for old in sorted(garbage):
                if old not in (state.panel_id, state.dock_id):
                    retire('deleteMessage', {'chat_id': cid, 'message_id': old})
            # The keyboard is cached as delivered, not as a live message. Only
            # remove its carrier after Telegram acknowledges the information panel.
            if hide_dock and published and state.dock_id and state.dock_id != state.panel_id:
                old_dock=state.dock_id
                # Keep the old ID until Telegram confirms deletion. A failed delete
                # can be retried on the next render; switching back to a reply
                # keyboard while deletion is in flight installs a new carrier.
                if dock is None:state.dock=None
                def mark_retiring():
                    if old_dock in state.retiring_docks:return False
                    state.retiring_docks.add(old_dock);return True
                if commit(mark_retiring):
                    retire('deleteMessage',{'chat_id':cid,'message_id':old_dock},on_done=lambda ok:state.finish_dock(old_dock,ok))
            if published and is_current() and on_published is not None:
                try:on_published()
                except Exception:log.exception('Panel publication cleanup failed chat=%s',cid)
