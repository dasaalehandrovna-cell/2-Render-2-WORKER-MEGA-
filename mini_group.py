"""Group entry points: a deep link is routing metadata, never an access grant."""
import base64
import hashlib
import hmac
import re
import struct
import threading
import time
from render_memory import Cache

DEFAULTS={'publish':True,'pin':True,'direct':True,'quick_add':True,
          'public_balance':False,'receipt':False,'telegram_input':True,'auto_operator':True}
PREFIX='mini_group:'
_LOCKS=[threading.RLock() for _ in range(32)]


def settings(bot,cid):
    rules=bot.chat_rules(cid)
    if not rules:return dict(DEFAULTS)
    defaults={PREFIX+k:'1' if v else '0' for k,v in DEFAULTS.items()}
    values=rules.get_settings(cid,defaults)
    return {k:values[PREFIX+k]=='1' for k in DEFAULTS}


def save(bot,cid,key,value):
    if key not in DEFAULTS or type(value) is not bool:raise ValueError('Неверная настройка Telegram.')
    rules=bot.chat_rules(cid)
    if not rules or not rules.registered(cid):raise PermissionError('Группа не подключена.')
    rules.set_setting(cid,PREFIX+key,'1' if value else '0');bot.MEGA.mark_dirty()
    return settings(bot,cid)


def flag(bot,cid,key):
    rules=bot.chat_rules(cid)
    return bool(rules and rules.get_setting(cid,PREFIX+key,'1' if DEFAULTS[key] else '0')=='1')


def token(secret,cid,add=False):
    if not secret or type(cid) is not int or not -(2**63)<=cid<0:raise ValueError('Некорректная группа.')
    body=struct.pack('>qB',cid,int(add))
    mac=hmac.digest(hmac.digest(b'GroupMiniApp/v1',secret.encode(),'sha256'),body,'sha256')[:16]
    return 'g_'+base64.urlsafe_b64encode(body+mac).decode().rstrip('=')


def decode(secret,value):
    if not secret or not isinstance(value,str) or not re.fullmatch(r'g_[A-Za-z0-9_-]{34}',value):raise ValueError('Некорректная ссылка группы.')
    try:
        raw=base64.urlsafe_b64decode(value[2:]+'==');cid,add=struct.unpack('>qB',raw[:9])
        if len(raw)!=25 or add not in (0,1) or not hmac.compare_digest(token(secret,cid,bool(add)),value):raise ValueError()
        return cid,bool(add)
    except (ValueError,struct.error):raise ValueError('Ссылка группы недействительна. Вызовите /app.') from None


_VERIFIED_MEMBER=Cache(1024)


def invalidate_member(bot,cid,uid):
    _VERIFIED_MEMBER.pop((str(bot.STORE.root),int(cid),int(uid)),None)


def member(bot,cid,uid):
    try:m=bot.TG.call('getChatMember',{'chat_id':cid,'user_id':uid},timeout=8)
    except Exception:raise RuntimeError('Не удалось проверить членство в группе.') from None
    active=isinstance(m,dict) and (m.get('user') or {}).get('id')==uid and not (m.get('user') or {}).get('is_bot') and (m.get('status') in ('creator','administrator','member') or (m.get('status')=='restricted' and m.get('is_member')))
    _VERIFIED_MEMBER[(str(bot.STORE.root),int(cid),int(uid))]=(time.monotonic()+60,bool(active),(m.get('user') or {}) if active else {})
    return bool(active)


def verified_auto_member(bot,cid,uid):
    # Only the app's implicit access needs this check. Never call it to accept
    # a genuine inbound Telegram message; that event already proves the sender.
    cached=_VERIFIED_MEMBER.get((str(bot.STORE.root),int(cid),int(uid)))
    if cached and cached[0]>time.monotonic():return cached[1]
    try:return member(bot,cid,uid)
    except RuntimeError:return False


def launch_target(bot,uid,start):
    import mini_app
    if not isinstance(start,str) or not start.startswith('g_'):return None
    cid,add=decode(bot.BOT_TOKEN,start)
    if not member(bot,cid,uid):raise PermissionError('Нет доступа к финансовому кабинету группы. Обратитесь к её администратору.')
    role=mini_app.access_role(bot,uid,cid)
    if not role and bot.chat_rules(cid) and bot.chat_rules(cid).registered(cid) and flag(bot,cid,'auto_operator'):
        from tenant_auth import group_role,remember_group_member
        if group_role(bot.tenant_directory(),cid,uid)!='blocked':
            verified=_VERIFIED_MEMBER.get((str(bot.STORE.root),int(cid),int(uid)))
            if verified and remember_group_member(bot.chat_rules(cid),cid,verified[2]):bot.MEGA.mark_dirty()
            role=mini_app.access_role(bot,uid,cid)
    if not role:raise PermissionError('Нет доступа к финансовому кабинету группы. Обратитесь к её администратору.')
    cfg=settings(bot,cid)
    return {'chat':str(cid),'add':bool(add and cfg['quick_add'] and role!='viewer')}


def publish(bot,cid,*,manual=False):
    """Single durable message; edit first; replace only on definite missing ID.

    Do not duplicate after an uncertain network response. A pin failure never
    prevents normal bookkeeping. No periodic Telegram calls.
    """
    if cid>=0:return False
    with _LOCKS[abs(cid)%len(_LOCKS)]:
        try:
            rules=bot.chat_rules(cid)
            if not rules or not rules.registered(cid):return False
            cfg=settings(bot,cid)
            if not manual and not cfg['publish']:return False
            name=bot._bot_username()
            if not name or not bot.BOT_TOKEN:return False
            base='https://t.me/'+name+'?startapp'
            link=base+'='+token(bot.BOT_TOKEN,cid) if cfg['direct'] else base
            keys=[[{'text':'📱 Открыть приложение','url':link}]]
            if cfg['quick_add']:keys.append([{'text':'＋ Добавить операцию','url':base+'='+token(bot.BOT_TOKEN,cid,True)}])
            title=next((str(x['title'])[:160] for x in rules.known_chats() if int(x['chat_id'])==cid),'Финансы группы')
            text='💼 '+title+'\nФинансовый кабинет группы. Доступ по назначенной роли.'
            p={'chat_id':cid,'text':text,'reply_markup':{'inline_keyboard':keys}}
            mid=int(rules.get_setting(cid,PREFIX+'message_id','0') or 0)
            created=False
            if mid:
                try:bot.TG.call('editMessageText',{**p,'message_id':mid},timeout=8)
                except Exception as exc:
                    desc=str(exc).lower()
                    if 'message is not modified' in desc:pass
                    elif getattr(exc,'code',0)==400 and ('message to edit not found' in desc or 'message can\'t be edited' in desc):mid=0
                    else:raise
            if not mid:
                sent=bot.TG.call('sendMessage',p,timeout=8)
                mid=int((sent or {}).get('message_id',0))
                if mid<=0:return False
                rules.set_setting(cid,PREFIX+'message_id',str(mid));bot.MEGA.mark_dirty();created=True
            if cfg['pin'] and (created or manual or rules.get_setting(cid,PREFIX+'pinned_id','0')!=str(mid)):
                try:
                    if bot.TG.call('pinChatMessage',{'chat_id':cid,'message_id':mid,'disable_notification':True},timeout=8):
                        rules.set_setting(cid,PREFIX+'pinned_id',str(mid));bot.MEGA.mark_dirty()
                except Exception:bot.LOG.info('Mini group pin unavailable chat=%s',cid)
            return True
        except Exception as exc:
            bot.LOG.warning('Mini group entry publication failed chat=%s reason=%s',cid,type(exc).__name__)
            return False


def unpin(bot,cid):
    # Only our own recorded entry, never a user's unrelated pin.
    with _LOCKS[abs(cid)%len(_LOCKS)]:
        rules=bot.chat_rules(cid)
        if not rules:return False
        mid=int(rules.get_setting(cid,PREFIX+'pinned_id','0') or 0)
        if not mid:return True
        try:
            if not bot.TG.call('unpinChatMessage',{'chat_id':cid,'message_id':mid},timeout=8):return False
            rules.set_setting(cid,PREFIX+'pinned_id','0');bot.MEGA.mark_dirty();return True
        except Exception:return False


def balance(bot,cid,uid):
    import mini_app
    if not mini_app.access_role(bot,uid,cid) or not flag(bot,cid,'public_balance'):return False
    if mini_app.restore_scope_busy(bot,cid):return False
    if not member(bot,cid,uid):return False
    # Recheck after the network call. No descriptions or account names posted.
    if not mini_app.access_role(bot,uid,cid) or not flag(bot,cid,'public_balance'):return False
    currency=bot.STORE.panel(cid).get('currency') or 'ARS'
    currency,_,summary,*_=bot.STORE.mini_day(cid,bot.today(),currency,limit=1)
    amount=summary['chat_balance'];n=abs(amount);sign='−' if amount<0 else ''
    bot.safe_call('sendMessage',{'chat_id':cid,'text':f'Баланс группы: {sign}{n//100:,}'.replace(',',' ')+f',{n%100:02d} {currency}'})
    return True
