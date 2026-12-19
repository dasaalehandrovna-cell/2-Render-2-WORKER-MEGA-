"""Opt-in Telegram Web App, same ledger, no browser-held business cache or bot token."""
import hashlib
import hmac
import json
import os
import re
import time
import secrets
import mini_group
from contextvars import ContextVar
from collections import Counter
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

LABEL='📱 Mini App'
OPEN_LABEL='📱 Открыть Mini App'


def url(bot):
    base=(bot.PUBLIC_URL or os.getenv('RENDER_EXTERNAL_URL','')).rstrip('/')
    try:
        parsed=urlsplit(base)
        if parsed.scheme=='https' and parsed.hostname and not (parsed.username or parsed.password or parsed.query or parsed.fragment) and parsed.path in ('','/'):
            return base+'/mini'
    except ValueError:pass
    return ''


def launch(bot,cid,uid):
    if int(cid)!=int(uid) or int(cid)<=0:
        return bot.safe_call('sendMessage',{'chat_id':cid,'text':'Откройте личный чат с ботом и отправьте /app. В приложении доступны ваши подключённые группы.'})
    address=url(bot)
    if not address:return bot.safe_call('sendMessage',{'chat_id':cid,'text':'Mini App выключен или не настроен HTTPS-адрес. Проверьте HTTPS-адрес сервиса.'})
    bot.safe_call('sendMessage',{'chat_id':cid,'text':'Полный кабинет доступен также через кнопку меню рядом с полем ввода.','reply_markup':{'keyboard':[[{'text':OPEN_LABEL}]],'resize_keyboard':True,'is_persistent':True}})
    return open_full(bot,cid,uid)


def open_full(bot,cid,uid):
    if cid!=uid or cid<=0:return None
    address=url(bot)
    if not address:return bot.safe_call('sendMessage',{'chat_id':cid,'text':'Не настроен HTTPS-адрес Mini App.'})
    return bot.safe_call('sendMessage',{'chat_id':cid,'text':'📱 Полный Mini App','reply_markup':{'inline_keyboard':[[{'text':OPEN_LABEL,'web_app':{'url':address}}]]}})


def authenticate(raw,token,now=None,*,with_start=False):
    if not token or not isinstance(raw,str) or not 0<len(raw)<=8192:raise PermissionError('Откройте приложение из Telegram.')
    try:
        pairs=parse_qsl(raw,keep_blank_values=True,strict_parsing=True,max_num_fields=32)
        fields=dict(pairs)
        if len(fields)!=len(pairs):raise ValueError()
        supplied=fields.pop('hash')
        if not re.fullmatch('[0-9a-f]{64}',supplied):raise ValueError()
        secret=hmac.digest(b'WebAppData',token.encode(),'sha256')
        check='\n'.join(k+'='+v for k,v in sorted(fields.items()))
        if not hmac.compare_digest(hmac.new(secret,check.encode(),hashlib.sha256).hexdigest(),supplied):raise ValueError()
        age=(time.time() if now is None else now)-int(fields['auth_date'])
        if not -30<=age<=3600:raise ValueError()
        user=json.loads(fields['user']);uid=user['id']
        if type(uid) is not int or not 0<uid<2**52 or user.get('is_bot'):raise ValueError()
        return (uid,fields.get('start_param','')) if with_start else uid
    except (ValueError,KeyError,TypeError,OverflowError,AttributeError):raise PermissionError('Сеанс Telegram недействителен или истёк. Откройте приложение заново.') from None


def base_manager(bot,uid,cid):
    return cid==uid or (cid<0 and bot.can_manage(cid,uid,'group'))


def access_role(bot,uid,cid):
    if cid<0 and cid in bot.system_routes()._disabled():return None
    if base_manager(bot,uid,cid):return 'owner'
    if cid>=0 or not hasattr(bot,'tenant_directory'):return None
    from tenant_auth import group_role,known_group_member
    controlling=bot.chat_owner(cid)
    if controlling and not bot.tenant_rules(controlling).registered(cid):return None
    rules=bot.chat_rules(cid)
    if not rules or not rules.registered(cid):return None
    directory=bot.tenant_directory()
    explicit=group_role(directory,cid,uid)
    if explicit=='blocked':return None
    if explicit:return explicit
    if mini_group.flag(bot,cid,'auto_operator') and known_group_member(directory,cid,uid) and mini_group.verified_auto_member(bot,cid,uid):return 'operator'
    return None


def allowed(bot,uid,cid):
    return bot.tenant_rules(uid).account_started() and access_role(bot,uid,cid) is not None


READ_ACTIONS=frozenset(('day','month','articles','category_detail','reserve','settings','form_begin','mini_view_set','calendar_days'))
OP_ACTIONS=frozenset(('create','parse_text'))
ACCOUNT_ACTIONS=frozenset(('edit','delete_preview','delete','assign','category_save','category_delete','reserve_enabled','reserve_save','reserve_delete','telegram_edit'))
ADMIN_ACTIONS=frozenset(('finance_mode','telegram_currency','timer','currency_mode','role_list','role_set','role_pick_begin','currency_add','currency_remove','group_entry_get','group_entry_set','group_entry_publish'))

def authorize_action(role,action,p):
    if role=='owner':return
    permitted=READ_ACTIONS
    if role in ('operator','accountant','admin'):permitted=permitted|OP_ACTIONS
    if role in ('accountant','admin'):permitted=permitted|ACCOUNT_ACTIONS
    if role=='admin':permitted=permitted|ADMIN_ACTIONS
    if not role or action not in permitted or (role=='operator' and action=='parse_text' and 'uid' in p):raise PermissionError('Недостаточно прав для этого действия.')


VIEW_PRESETS=('premium','enterprise','modules','dashboard','minimal','terminal','hybrid')
PRESET_LAYOUT={'premium':'cards','enterprise':'table','modules':'cards','dashboard':'cards','minimal':'cards','terminal':'compact','hybrid':'table'}
JOURNAL_VIEWS=('classic','journal','bottom','running','compact')
JOURNAL_FLAGS={'numbering':True,'bold':True,'categories':False,'show_time':False,'colored':True,'lines':True,'single_line':True,'sticky_totals':False}
VIEW_DEFAULT={'journal_view':'classic',**JOURNAL_FLAGS,'preset':'minimal','theme':'auto','button_size':'normal','button_shape':'rounded','layout':'cards','summary':'top','order':'newest','balance_only':False}
VIEW_OPTIONS={'journal_view':JOURNAL_VIEWS,**{k:(True,False) for k in JOURNAL_FLAGS},'preset':VIEW_PRESETS,'theme':('auto','light','dark'),'button_size':('small','normal','large'),'button_shape':('square','rounded','oval'),'layout':('cards','compact','table'),'summary':('top','bottom'),'order':('newest','oldest'),'balance_only':(True,False)}

def view_settings(bot,uid,cid):
    rules=bot.tenant_rules(uid)
    if not hasattr(rules,'get_setting'):return {**VIEW_DEFAULT,'currency_decimals':{}}
    try:value=json.loads(rules.get_setting(uid,'mini_view:'+str(cid),'{}'))
    except (ValueError,TypeError):value={}
    if not isinstance(value,dict):value={}
    precision=value.get('currency_decimals',{})
    precision={k:v for k,v in precision.items() if isinstance(k,str) and re.fullmatch(r'[A-Z0-9]{2,12}',k) and type(v) is bool} if isinstance(precision,dict) else {}
    return {**{k:value[k] if k in value and type(value[k]) is type(v) and value[k] in VIEW_OPTIONS[k] else v for k,v in VIEW_DEFAULT.items()},'currency_decimals':precision}

def save_view_settings(bot,uid,cid,p):
    key=p.get('key');value=p.get('value')
    if key=='currency_decimals':
        code=p.get('currency')
        if type(value) is not bool or not isinstance(code,str) or code not in bot.STORE.currencies(cid):raise ValueError('Некорректная валюта или точность.')
    elif key not in VIEW_DEFAULT or type(value) is not type(VIEW_DEFAULT[key]) or value not in VIEW_OPTIONS[key]:raise ValueError('Некорректная настройка приложения.')
    rules=bot.tenant_rules(uid);name='mini_view:'+str(cid)
    with rules.connection(uid) as db:
        db.execute('BEGIN IMMEDIATE')
        row=db.execute('SELECT value FROM settings WHERE key=?',(name,)).fetchone()
        try:current=json.loads(row[0]) if row else {}
        except (ValueError,TypeError):current={}
        if not isinstance(current,dict):current={}
        if key=='currency_decimals':
            precision=current.get(key,{})
            if not isinstance(precision,dict):precision={}
            precision[code]=value;current[key]=precision
        else:current[key]=value
        if key=='preset':current['layout']=PRESET_LAYOUT[value]
        if key=='journal_view':current['summary']='bottom' if value=='bottom' else 'top'
        db.execute('INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',(name,json.dumps(current,separators=(',',':'))))
    bot.MEGA.mark_dirty()
    return {'notice':'Настройка Mini App сохранена.','appearance':view_settings(bot,uid,cid)}


# Short-lived selection metadata only; no access grant and no business-state lock.
from render_memory import Cache
_MEMBER_PICK=Cache(512)


def member_pick_key(bot,uid):
    return (str(bot.STORE.root),int(uid))


def begin_member_pick(bot,uid,cid):
    key=member_pick_key(bot,uid)
    request_id=secrets.randbelow(2**31-1)+1
    pending={'chat':cid,'request_id':request_id,'expires':time.monotonic()+600,'selected':None}
    _MEMBER_PICK[key]=pending
    keyboard={'keyboard':[[{'text':'Выбрать пользователя Telegram','request_users':{'request_id':request_id,'user_is_bot':False,'max_quantity':1,'request_name':True,'request_username':True}}]],'resize_keyboard':True,'one_time_keyboard':True}
    try:
        result=bot.TG.call('sendMessage',{'chat_id':uid,'text':'Выберите участника группы '+str(cid)+'. Затем вернитесь в права этой группы в Mini_app и обновите список. Роль назначается только после вашего подтверждения.','reply_markup':keyboard},timeout=8)
        if not isinstance(result,dict) or not result.get('message_id'):raise ValueError('send failed')
    except Exception:
        if _MEMBER_PICK.get(key) is pending:_MEMBER_PICK.pop(key,None)
        raise ValueError('Не удалось отправить выбор. Откройте личный чат с ботом и нажмите /start, затем повторите.') from None
    name=bot._bot_username()
    return {'notice':'Кнопка выбора отправлена в личный чат с ботом.','bot_url':'https://t.me/'+name if name else '', 'expires_in':600}


def receive_member_pick(bot,msg):
    """Handle Telegram service updates before finance/forwarding; verification is in role_list."""
    chat=msg.get('chat') or {};sender=msg.get('from') or {};uid=sender.get('id')
    shared=msg.get('users_shared')
    if not isinstance(shared,dict) or chat.get('type')!='private' or type(uid) is not int or uid<=0 or chat.get('id')!=uid or sender.get('is_bot'):return
    key=member_pick_key(bot,uid);pending=_MEMBER_PICK.get(key)
    if not pending or pending['expires']<time.monotonic() or pending['request_id']!=shared.get('request_id') or pending['selected'] is not None:return
    users=shared.get('users')
    if not isinstance(users,list) or len(users)!=1 or not isinstance(users[0],dict):return
    target=users[0].get('user_id')
    if type(target) is not int or not 0<target<2**52:return
    _MEMBER_PICK[key]={**pending,'selected':target}
    address=url(bot)
    markup={'keyboard':[[{'text':OPEN_LABEL}]],'resize_keyboard':True,'is_persistent':True} if address else {'remove_keyboard':True}
    bot.deferred_call('sendMessage',{'chat_id':uid,'text':'Пользователь выбран. Вернитесь в Mini_app, выберите группу '+str(pending['chat'])+' и обновите список участников. Членство будет проверено до назначения прав.','reply_markup':markup})


def finish_member_pick(bot,uid,cid,rules):
    from tenant_auth import remember_group_member
    key=member_pick_key(bot,uid);pending=_MEMBER_PICK.get(key)
    if not pending or pending['chat']!=cid:return {'state':'idle'}
    if pending['expires']<time.monotonic():
        if _MEMBER_PICK.get(key) is pending:_MEMBER_PICK.pop(key,None)
        return {'state':'expired'}
    target=pending['selected']
    if target is None:return {'state':'waiting'}
    try:m=bot.TG.call('getChatMember',{'chat_id':cid,'user_id':target},timeout=8)
    except Exception:return {'state':'retry','notice':'Не удалось проверить членство. Обновите список ещё раз.'}
    if _MEMBER_PICK.get(key) is not pending:return {'state':'waiting'}
    if access_role(bot,uid,cid) not in ('owner','admin'):raise PermissionError('Права изменились.')
    user=m.get('user') or {} if isinstance(m,dict) else {}
    active=isinstance(m,dict) and (m.get('status') in ('creator','administrator','member') or (m.get('status')=='restricted' and m.get('is_member')))
    if not active or user.get('id')!=target or user.get('is_bot'):
        _MEMBER_PICK.pop(key,None)
        return {'state':'rejected','notice':'Выбранный пользователь не подтверждён как участник этой группы.'}
    if remember_group_member(rules,cid,user):bot.MEGA.mark_dirty()
    _MEMBER_PICK.pop(key,None)
    return {'state':'selected','id':str(target),'notice':'Членство подтверждено. Выберите роль и сохраните.'}


def role_api(bot,uid,cid,p,role):
    from tenant_auth import GROUP_ROLES,group_roles,set_group_role,group_members,remember_group_member
    if cid>=0 or role not in ('owner','admin'):raise PermissionError('Только управляющий группы.')
    directory=bot.tenant_directory();rules=bot.chat_rules(cid)
    if not rules or not rules.registered(cid):raise PermissionError('Группа не подключена.')
    owner=directory.owner(cid) or bot.OWNER_ID
    if p['action']=='role_pick_begin':return begin_member_pick(bot,uid,cid)
    if p['action']=='role_list':
        selection=finish_member_pick(bot,uid,cid,rules)
        admins_ok=False;total=None
        if p.get('refresh_members',True):
            try:
                admins=bot.TG.call('getChatAdministrators',{'chat_id':cid},timeout=5)
                if isinstance(admins,list):
                    for m in admins:
                        if isinstance(m,dict) and remember_group_member(rules,cid,m.get('user') or {}):bot.MEGA.mark_dirty()
                    admins_ok=True
            except Exception:pass
            try:
                count=bot.TG.call('getChatMemberCount',{'chat_id':cid},timeout=5)
                if type(count) is int and count>=0:total=count
            except Exception:pass
        granted=group_roles(directory,cid);known=group_members(directory,cid)
        candidates=[{'id':str(k),'title':v} for k,v in known.items() if k not in (uid,owner) and not bot.system_owner(k) and k not in granted]
        return {'owner':str(owner),'members':[{'id':str(k),'role':v,'title':known.get(k,str(k))} for k,v in sorted(granted.items())], 'candidates':candidates,'known_count':len(known),'total_count':total,'granted_count':sum(v!='blocked' for v in granted.values()),'auto_operator':mini_group.flag(bot,cid,'auto_operator'),'selection':selection,'admins_refreshed':admins_ok,'can_grant_admin':role=='owner'}
    target=p.get('user_id');new=p.get('role');expected=p.get('expected','')
    if not isinstance(target,str) or not re.fullmatch('[1-9][0-9]{0,15}',target) or int(target)>=2**52 or new not in GROUP_ROLES|{''} or expected not in GROUP_ROLES|{''}:raise ValueError('Неверный Telegram ID или роль.')
    target=int(target)
    if target in (uid,owner) or bot.can_manage(cid,target,'group'):raise PermissionError('Нельзя изменять собственные права или права владельца.')
    old=group_roles(directory,cid).get(target,'')
    if old!=expected:raise ValueError('Права изменились. Обновите список.')
    if role!='owner' and ('admin' in (old,new)):raise PermissionError('Администраторов назначает владелец группы.')
    if new and new!='blocked':
        m=bot.TG.call('getChatMember',{'chat_id':cid,'user_id':target},timeout=8)
        if not isinstance(m,dict) or (m.get('user') or {}).get('id')!=target or (m.get('user') or {}).get('is_bot') or not (m.get('status') in ('creator','administrator','member') or (m.get('status')=='restricted' and m.get('is_member'))):raise ValueError('Пользователь должен состоять в группе.')
    # Recheck after the remote call; permission changes take effect on next request.
    if access_role(bot,uid,cid)!=role or group_roles(directory,cid).get(target,'')!=old:raise PermissionError('Права изменились. Обновите список.')
    set_group_role(rules,cid,target,new or 'blocked',expected=old,actor=uid if role=='admin' else None);bot.MEGA.mark_dirty()
    if new and new!='blocked':remember_group_member(rules,cid,m.get('user') or {})
    return {'notice':'Доступ сохранён.' if new and new!='blocked' else 'Доступ заблокирован.'}


def is_owner(bot,uid):
    return bool(bot.system_owner(uid)) if hasattr(bot,'system_owner') else uid==bot.OWNER_ID


def scope_id(bot,cid):
    return bot.STORE.finance_id(cid)


def restore_scope_busy(bot,cid):
    # A restore of all chats still blocks all writes. A personal restore only
    # affects its physical business scope, including both unified owners.
    if any(j.get('scope')=='all' for j in getattr(bot,'RESTORE_ACTIVE_JOBS',{}).copy().values()):return True
    target=scope_id(bot,cid)
    return any(busy==cid or scope_id(bot,busy)==target for busy in bot.RESTORE_BUSY.copy())


def data(bot,uid,payload,verified_start=""):
    from storage import BUSINESS_SCOPE
    if not isinstance(payload,dict):raise ValueError('Некорректный запрос')
    cid=int(payload.get('chat',uid))
    token=BUSINESS_SCOPE.set((bot.STORE,cid,scope_id(bot,cid)))
    begun=time.perf_counter();failed=False
    try:return _data(bot,uid,payload,verified_start)
    except Exception as exc:
        failed=True
        action=payload.get('action')
        if isinstance(action,str) and action.startswith(('restore_','legacy_restore_')):
            bot.LOG.warning('RESTORE API failed action=%s target=%s type=%s',action[:48],cid,type(exc).__name__)
        elif action in ('chat_audit','chat_reconcile','chats','forward'):
            bot.LOG.warning('CHAT API failed action=%s target=%s type=%s',action,cid,type(exc).__name__)
        elif isinstance(action,str) and (action in FORM_KINDS or action in ('delete','category_delete','currency_add','currency_remove','currency_mode','reserve_enabled','mini_view_set','finance_mode','display_setting')):
            bot.LOG.warning('MINI mutation failed action=%s target=%s type=%s',action[:48],cid,type(exc).__name__)
        raise
    finally:
        from mini_diag import sample
        sample('api',(time.perf_counter()-begun)*1000,failed);BUSINESS_SCOPE.reset(token)


def confirm_catalog_group(bot,uid,cid,title,kind):
    """Telegram already confirmed bot membership. Do not transfer existing ownership."""
    rules=bot.system_routes()
    changed=rules.catalog_seen(cid,title,kind)
    if kind!='channel':
        owner=bot.chat_owner(cid)
        # Positive bot membership permits the configured system owner to manage the bot's group.
        # A former Telegram-admin suspension of a system-owned group is not a bot departure.
        if cid in rules._disabled() and (owner is None or bot.system_owner(owner)):
            changed=rules.remember(cid,title,kind) or changed
        account=owner if owner is not None else uid
        # The system catalogue is global; a finance cabinet still needs its
        # own verified administrator and must never steal another tenant.
        if cid not in rules._disabled() and (owner is None or not bot.tenant_rules(account).legacy_registered(cid)):
            try:
                m=bot.TG.call('getChatMember',{'chat_id':cid,'user_id':account},timeout=5)
                if isinstance(m,dict) and m.get('status') in ('creator','administrator') and rules.catalog_status(cid)!='left':
                    own=bot.tenant_rules(account)
                    bot.tenant_directory().claim(cid,account,own)
                    changed=own.remember(cid,title,kind) or changed
            except Exception as exc:bot.LOG.info('CHAT finance attach not confirmed chat=%s type=%s',cid,type(exc).__name__)
    if changed:
        bot.MEGA.mark_dirty()
        bot.LOG.info('CHAT catalogue confirmed chat=%s kind=%s',cid,kind)
    return changed


def check_restore_route_targets(bot,uid,source,target,modules,allowed):
    """Verify referenced recipients, before SQLite write transactions; getChat does not guarantee delivery."""
    import restore
    from contextlib import closing
    candidates=set()
    for f in modules:
        if f.stem!='forwarding':continue
        with closing(restore.ro_sqlite(f)) as db:
            candidates.update(int(r[0]) for r in db.execute('SELECT dest_chat FROM routes WHERE normal_enabled=1 OR finance_enabled=1'))
    candidates={c for c in candidates if c and c not in (source,target) and c not in allowed}
    if not candidates:return allowed
    # No call for a runtime without Telegram credentials (offline test/import).
    if not bot.BOT_TOKEN:return allowed
    bid=None
    if any(c<0 for c in candidates):
        try:bid=int(bot.TG.call('getMe',timeout=5)['id'])
        except Exception:pass
    for cid in sorted(candidates):
        try:
            if cid<0:
                if bid is None:continue
                member=bot.TG.call('getChatMember',{'chat_id':cid,'user_id':bid},timeout=5)
                if member.get('status') not in ('creator','administrator','member') and not (member.get('status')=='restricted' and member.get('is_member')):continue
            info=bot.TG.call('getChat',{'chat_id':cid},timeout=5)
            kinds=('private',) if cid>0 else ('group','supergroup','channel')
            if info.get('id')!=cid or info.get('type') not in kinds:continue
            # Do not create another chat's business database during migration.
            # Record only verified routing metadata; audit attaches its cabinet separately.
            if bot.system_routes().catalog_seen(cid,info.get('title') or str(cid),info['type']):bot.MEGA.mark_dirty()
            if not bot.system_routes().registered(cid):continue
            allowed.add(cid)
            bot.LOG.info('RESTORE route verified chat=%s',cid)
        except Exception as exc:bot.LOG.info('RESTORE route unconfirmed chat=%s type=%s',cid,type(exc).__name__)
    return allowed


def audit_known_chats(bot,uid,payload):
    """Paged Telegram checks; positive membership updates the global catalogue."""
    if not is_owner(bot,uid):raise PermissionError('Проверка всех чатов доступна владельцу системы.')
    page=payload.get('page',0)
    if type(page) is not int or not 0<=page<=10000:raise ValueError('Некорректная страница.')
    accounts=bot.system_owner_ids() if hasattr(bot,'system_owner_ids') else {uid}
    known={int(r['chat_id']):dict(r) for account in accounts for r in bot.tenant_rules(account).known_chats()}
    known.update({int(r['chat_id']):dict(r) for r in bot.system_routes().known_chats()})
    # Restore may introduce group files absent from the registry. Include those
    # groups, but never enumerate other tenants' private DBs.
    for path in Path(bot.STORE.root).glob('chat_-*'):
        try:gid=int(path.name[5:])
        except ValueError:continue
        if gid<0 and path.is_dir():known.setdefault(gid,{'chat_id':gid,'title':f'Группа {gid}','chat_type':'historical'})
    # Stable ID ordering prevents metadata changes from skipping a page.
    items=sorted((r for r in known.values() if payload.get('_include_inactive') is True or r['chat_type']!='inactive'),key=lambda r:(int(r['chat_id'])>0,int(r['chat_id'])))
    # Bounded sequential calls, one page per explicit click; do not cache or
    # infer removal from network failures or inaccessible private dialogs.
    batch=items[page*5:(page+1)*5];rows=[]
    me=None
    if any(int(r['chat_id'])<0 for r in batch):
        try:
            info=bot.TG.call('getMe',timeout=5)
            if isinstance(info,dict) and type(info.get('id')) is int:me=info
        except Exception as exc:bot.LOG.warning('CHAT getMe failed type=%s',type(exc).__name__)
    for r in batch:
        cid=int(r['chat_id']);title=str(r['title'])[:160];state='unknown';member='';pin=False
        try:
            if cid<0 and me is not None:
                m=bot.TG.call('getChatMember',{'chat_id':cid,'user_id':me['id']},timeout=5)
                if isinstance(m,dict):
                    member=str(m.get('status',''))
                    if member in ('creator','administrator','member') or (member=='restricted' and m.get('is_member')):state='present'
                    elif member in ('left','kicked','restricted'):state='absent'
                    pin=member=='creator' or (member=='administrator' and bool(m.get('can_pin_messages')))
            elif cid>0:
                info=bot.TG.call('getChat',{'chat_id':cid},timeout=5)
                if isinstance(info,dict) and info.get('id')==cid:
                    state='private_known'
                    if info.get('type')=='private' and bot.system_routes().catalog_seen(cid,title,'private'):bot.MEGA.mark_dirty()
        except Exception as exc:
            # Telegram's explicit removal errors only; 400 chat not found,
            # 429 and network errors are inconclusive.
            msg=str(exc).lower();code=getattr(exc,'code',0)
            if cid<0 and code==403 and ('kicked' in msg or 'not a member' in msg or 'not a participant' in msg):state='absent'
        kind=r.get('chat_type','historical');registered=False
        if state=='present':
            if kind not in ('group','supergroup','channel'):
                try:
                    info=bot.TG.call('getChat',{'chat_id':cid},timeout=5)
                    if info.get('id')==cid and info.get('type') in ('group','supergroup','channel'):
                        kind=info['type'];title=str(info.get('title') or title)[:160]
                except Exception:pass
                if kind not in ('group','supergroup','channel'):
                    cached=bot.system_routes().catalog_cache.get(cid)
                    kind=cached[1] if cached and cached[1] in ('group','supergroup','channel') else 'supergroup'
            confirm_catalog_group(bot,uid,cid,title,kind)
        registered=bot.system_routes().registered(cid)
        rows.append({'id':str(cid),'title':title,'kind':'group' if cid<0 else 'private','chat_type':kind,'status':state,'member_status':member,'can_pin':pin,'registered':registered,'available_in_app':bool(cid<0 and kind!='channel' and allowed(bot,uid,cid))})
    return {'rows':rows,'page':page,'total':len(items),'more':(page+1)*5<len(items)}


def archived_chats(bot,uid):
    if not is_owner(bot,uid):raise PermissionError('Только владелец системы.')
    accounts=bot.system_owner_ids() if hasattr(bot,'system_owner_ids') else {uid}
    rows={int(r['chat_id']):r for account in accounts for r in bot.tenant_rules(account).known_chats() if r['chat_type']=='inactive'}
    return {'rows':[{'id':str(cid),'title':str(r['title'])[:160]} for cid,r in sorted(rows.items()) if cid<0]}


def reconcile_restore_chats(bot,uid):
    """Telegram checks in HEAVY; preserve data and route flags, suspend only confirmed absences."""
    rules=bot.system_routes()
    try:
        page=0;archived=0;unknown=0
        while True:
            result=audit_known_chats(bot,uid,{'page':page,'_include_inactive':True})
            for row in result['rows']:
                cid=int(row['id'])
                if cid>=0:continue
                if row['status']=='unknown':unknown+=1
                if row['status']!='absent':continue
                owner=bot.chat_owner(cid)
                kind=row.get('chat_type');kind=kind if kind in ('group','supergroup','channel') else 'supergroup'
                rules.catalog_seen(cid,row['title'],kind,status='left')
                rules.suspend(cid)
                if owner:
                    own=bot.tenant_rules(owner)
                    own.observe(cid,row['title'],kind,status='left',source='membership')
                    own.suspend(cid)
                archived+=1
            if not result['more']:break
            page+=1
        if archived:bot.MEGA.mark_dirty()
        return {'archived':archived,'unknown':unknown}
    except Exception:
        bot.LOG.exception('Post restore chat audit failed')
        return {'archived':None,'unknown':None}


def group_catalog_candidates(bot,uid):
    """One candidate set for finance, group settings, restore and reminder pickers.

    Candidates are not access grants. Each consumer applies its own role policy.
    The system catalogue supplies labels; owner bindings/explicit roles decide access.
    """
    accounts=bot.system_owner_ids() if is_owner(bot,uid) else {uid}
    known={int(x['chat_id']):x for account in accounts for x in bot.tenant_rules(account).known_chats() if int(x['chat_id'])<0}
    if is_owner(bot,uid):
        for x in bot.system_routes().known_chats():
            gid=int(x['chat_id'])
            if gid<0 and (gid not in known or x['chat_type'] in ('group','supergroup','channel','inactive')):known[gid]=x
    for path in Path(bot.STORE.root).glob('chat_-*/forwarding.sqlite3'):
        try:gid=int(path.parent.name[5:])
        except ValueError:continue
        if gid<0:known.setdefault(gid,{'chat_id':gid,'title':f'Группа {gid}','chat_type':'historical'})
    return sorted(known.values(),key=lambda x:(str(x['title']).casefold(),int(x['chat_id'])))


def _data(bot,uid,payload,verified_start=""):
    if not isinstance(payload,dict):raise ValueError('Некорректный запрос')
    action=payload.get('action')
    rules=bot.tenant_rules(uid)
    if not rules.account_started() and rules.remember(uid,str(uid),'private'):bot.MEGA.mark_dirty()
    if not allowed(bot,uid,uid):raise PermissionError('Нет доступа к аккаунту.')
    if action=='chat_audit':
        return audit_known_chats(bot,uid,{'page':payload.get('page',0),'_include_inactive':True})
    if action=='chat_archive':return archived_chats(bot,uid)
    if action=='chat_reconcile':
        if not is_owner(bot,uid):raise PermissionError('Только владелец системы.')
        return reconcile_restore_chats(bot,uid)
    if action=='chats':
        target=mini_group.launch_target(bot,uid,verified_start)
        chats=[{'id':str(uid),'title':'Личный чат','role':'owner'}]
        for item in group_catalog_candidates(bot,uid):
            cid=int(item['chat_id'])
            if item['chat_type'] in ('channel','inactive'):continue
            role=access_role(bot,uid,cid)
            if role:
                title=item['title']
                if item['chat_type'] in ('historical','discovered'):
                    own=bot.chat_rules(cid)
                    if own:title=next((x['title'] for x in own.known_chats() if int(x['chat_id'])==cid),title)
                    if title==item['title'] and item['chat_type']=='historical':
                        entry=bot.system_routes().catalog_cache.get(cid)
                        if entry:title=entry[0]
                chats.append({'id':str(cid),'title':str(title)[:160],'role':role})
        if target and not any(x['id']==target['chat'] for x in chats):raise PermissionError('Группа недоступна.')
        return {'chats':chats,'launch':target,'today':bot.today(),'owner_scope':{'available':is_owner(bot,uid) and uid!=bot.OWNER_ID,'shared':scope_id(bot,uid)!=uid,'id':str(scope_id(bot,uid))}}
    cid=int(payload.get('chat',uid))
    if not allowed(bot,uid,cid):raise PermissionError('Нет доступа к этому чату.')
    if restore_scope_busy(bot,cid):raise RuntimeError('Восстановление базы. Повторите позже.')
    role=access_role(bot,uid,cid);authorize_action(role,action,payload)
    if payload.get('business_scope') is not None and str(payload['business_scope'])!=str(scope_id(bot,cid)):
        raise ValueError('Контур изменился. Откройте приложение заново.')
    if action in ('group_entry_get','group_entry_set','group_entry_publish'):
        if cid>=0 or role not in ('owner','admin'):raise PermissionError('Только управляющий группы.')
        if action=='group_entry_get':return {'integration':mini_group.settings(bot,cid)}
        if action=='group_entry_publish':
            if not mini_group.publish(bot,cid,manual=True):raise ValueError('Не удалось опубликовать кнопку. Проверьте права бота.')
            return {'notice':'Кнопка опубликована или обновлена.'}
        key=payload.get('key');value=payload.get('value');cfg=mini_group.save(bot,cid,key,value)
        if key=='pin' and not value:
            ok=mini_group.unpin(bot,cid)
        elif key in ('publish','pin','direct','quick_add') and cfg['publish']:
            ok=mini_group.publish(bot,cid,manual=(key=='pin' and value))
        else:ok=True
        return {'integration':cfg,'notice':'Настройка сохранена.' if ok else 'Настройка сохранена; кнопку не удалось обновить. Проверьте права бота.'}
    if action in ('role_list','role_set','role_pick_begin'):return role_api(bot,uid,cid,payload,role)
    if action=='mini_view_set':return save_view_settings(bot,uid,cid,payload)
    if action=='calendar_days':
        month=payload.get('month');currency=payload.get('currency')
        if not isinstance(month,str) or not re.fullmatch(r'[0-9]{4}-(?:0[1-9]|1[0-2])',month) or not 1<=int(month[:4])<=9998:raise ValueError('Некорректный месяц.')
        if currency not in bot.STORE.currencies(cid):raise ValueError('Некорректная валюта.')
        return {'month':month,**bot.STORE.calendar_activity(cid,month,currency)}
    if action=='group_attach':
        if cid!=uid:raise PermissionError('Откройте личный чат.')
        group=payload.get('group_id')
        if not isinstance(group,str) or not re.fullmatch(r'-[0-9]{5,19}',group):raise ValueError('Введите ID группы.')
        if is_owner(bot,uid):
            # Explicit discovery of a chat not yet seen by the bot. Verify bot membership, not owner's Telegram role.
            gid=int(group)
            me=bot.TG.call('getMe',timeout=5)
            m=bot.TG.call('getChatMember',{'chat_id':gid,'user_id':int(me['id'])},timeout=5)
            if not (m.get('status') in ('creator','administrator','member') or (m.get('status')=='restricted' and m.get('is_member'))):raise ValueError('Бот не состоит в этом чате.')
            info=bot.TG.call('getChat',{'chat_id':gid},timeout=5)
            if info.get('id')!=gid or info.get('type') not in ('group','supergroup','channel'):raise ValueError('Не удалось подтвердить чат Telegram.')
            confirm_catalog_group(bot,uid,gid,info.get('title') or str(gid),info['type'])
        elif not bot._user_attach_group_from_private(uid,group):raise ValueError('Не удалось подключить группу. Проверьте ID и права администратора.')
        return {'notice':'Чат подключён.','reload':True}
    if action=='diagnostics':
        if cid!=uid or not is_owner(bot,uid):raise PermissionError('Только владелец.')
        import mini_diag
        if 'mode' in payload:mini_diag.set_mode(payload['mode'],payload.get('minutes',0))
        return mini_diag.status()
    if action=='owner_scope_set':
        if cid!=uid or not is_owner(bot,uid) or uid==bot.OWNER_ID:raise PermissionError('Только дополнительный владелец.')
        enabled=payload.get('enabled')
        if type(enabled) is not bool:raise ValueError('Неверный режим')
        if str(payload.get('expected'))!=str(scope_id(bot,cid)):raise ValueError('Контур изменился. Обновите приложение.')
        if cid in bot.RESTORE_PENDING:raise ValueError('Сначала отмените восстановление.')
        bot.set_screen(cid,'business_modes')
        bot._switch_owner_scope(cid,uid,bot.OWNER_SHARED_ON if enabled else bot.OWNER_SHARED_OFF)
        return {'notice':'Контур изменён. Откройте приложение заново.','reload':True}
    if action!='day':
        if action not in FULL_ACTIONS:raise ValueError('Неизвестное действие')
        from fast_engine import TIMEOUT_CONTEXT
        token=TIMEOUT_CONTEXT.set((cid,bot.STORE.timers(cid)))
        try:return full_data(bot,uid,payload,cid)
        finally:TIMEOUT_CONTEXT.reset(token)
    day=date.fromisoformat(str(payload.get('day') or bot.today())).isoformat()
    currency=str(payload.get('currency') or '')
    page=payload.get('page',0)
    if type(page) is not int or not 0<=page<=10000:raise ValueError('Неверная страница')
    # Bounded page, no all-ledger load, and no Telegram call on navigation.
    if not currency:
        saved=bot.STORE.panel(cid).get('currency')
        if saved in bot.STORE.currencies(cid):currency=saved
    appearance=view_settings(bot,uid,cid)
    currency,codes,summary,count,rows,more=bot.STORE.mini_day(cid,day,currency,page=page,ascending=appearance['order']=='oldest',journal=True)
    reserve=summary.pop('_reserve')
    return {'reserve':{k:(v if k=='enabled' else str(v)) for k,v in reserve.items()},'chat':str(cid),'role':role,'appearance':appearance,'day':day,'currency':currency,'currencies':codes,'page':page,'more':more,
            'summary':{k:str(v) for k,v in summary.items()},'count':count,
            'rows':[{'uid':r['uid'],'revision':r['revision'],'amount':str(r['amount_minor']),
                     'note':r['note'],'category':r['category_name'] or ('Без статьи' if r['amount_minor']<0 else ''),
                     'number':r['month_number'],'after':str(r['after']),'created_at':r['created_at']} for r in rows]}


FULL_ACTIONS=frozenset('menu_open menu_read menu_click menu_input menu_leave forward_owner_set native_picker finance_mode export open_module google google_mode google_report google_period google_repair google_display google_check google_connect_begin google_connect_finish google_disconnect forward forward_set telegram_currency memory settings timer preference mode interface display_setting currency_mode month articles reserve parse_text telegram_edit create edit delete_preview delete assign category_save category_delete category_detail currency_add currency_remove reserve_enabled reserve_save reserve_delete form_begin reminder_list reminder_save reminder_state restore_apply restore_cancel restore_prepare restore_direct restore_direct_selected legacy_restore_apply legacy_restore_cancel restore_cancel_all'.split())

def _integer(value,lo,hi):
    if type(value) is not int or not lo<=value<=hi:raise ValueError('Неверное число')
    return value


def _day(value):
    d=date.fromisoformat(str(value))
    if not 2000<=d.year<=2100:raise ValueError('Дата вне диапазона')
    return d.isoformat()


def _tx(payload,currency):
    from finance_parser import Transaction
    raw=payload.get('amount');note=payload.get('note','')
    if not isinstance(raw,str) or not re.fullmatch(r'-?\d{1,13}',raw) or not isinstance(note,str) or len(note)>1000:raise ValueError('Некорректная сумма или описание')
    return Transaction(int(raw),currency,note.strip(),False)


def _text_transaction(bot,payload,currency,editing=False):
    from finance_business import parse_financial_message,finance_input_issue
    raw=payload.get('text')
    if not isinstance(raw,str) or not raw.strip() or len(raw)>1000 or raw.lstrip().startswith('/') or re.search(r'(?m)^\s*(?:@[A-Za-z0-9_]{5,32}\s+)?✏️UID:',raw):raise ValueError('Введите финансовый текст до 1000 символов')
    txs=bot._parse_edit_transaction(raw,currency) if editing else parse_financial_message(raw,default_currency=currency,allow_legacy=True)
    if len(txs)!=1:raise ValueError(finance_input_issue(raw,txs) or 'В тексте не найдена сумма')
    tx=txs[0]
    if editing and (tx.currency!=currency or tx.ambiguous):raise ValueError('Нужна одна однозначная сумма в исходной валюте')
    return tx


def _record(store,cid,currency,payload):
    uid=payload.get('uid');rev=payload.get('revision')
    if not isinstance(uid,str) or not re.fullmatch(r'[A-Za-z0-9:_-]{8,160}',uid):raise ValueError('Некорректный UID')
    _integer(rev,1,2**53-1)
    rec=store.transaction_by_uid(cid,uid,numbered=False)
    if not rec or rec['currency']!=currency or rec['revision']!=rev:raise ValueError('Запись изменилась. Обновите экран.')
    return rec


def _ticket(bot,uid,cid,currency,rows,expires):
    body=json.dumps([uid,cid,scope_id(bot,cid),currency,expires,[(r['uid'],r['revision'],str(r['amount_minor'])) for r in rows]],separators=(',',':'))
    return hmac.new(hmac.digest(b'MiniAppDelete',bot.BOT_TOKEN.encode(),'sha256'),body.encode(),'sha256').hexdigest()


def _readable(text):
    # Telegram HTML is not injected into the browser DOM.
    from html import unescape
    return unescape(re.sub(r'</?(?:b|i|code|pre|u|s|strong|em|a)(?:\s[^>]*)?>','',str(text)))


# Web form deadlines are signed, not stored as one timer/thread per user.
FORM_KINDS={'create':'edit','edit':'edit','assign':'category','category_save':'category',
            'reserve_save':'reserve','reserve_delete':'reserve','forward_set':'forward','forward_owner_set':'forward',
            'reminder_save':'reminder','reminder_state':'reminder','google_period':'dates',
            'google_connect_finish':'dates','google_disconnect':'dates','restore_apply':'restore','restore_prepare':'restore','restore_direct':'restore','restore_direct_selected':'restore','legacy_restore_apply':'restore'}


def _signed(bot,domain,fields):
    return hmac.new(hmac.digest(domain,bot.BOT_TOKEN.encode(),'sha256'),json.dumps(fields,separators=(',',':'),ensure_ascii=False).encode(),'sha256').hexdigest()


def form_begin(bot,uid,cid,kind):
    if kind not in set(FORM_KINDS.values()):raise ValueError('Неизвестная форма')
    ttl=bot.STORE.timers(cid)[kind];expires=int(time.time())+ttl if ttl else 0
    return {'kind':kind,'expires':expires,'form_ticket':_signed(bot,b'MiniAppForm',[uid,cid,scope_id(bot,cid),kind,expires])}


def check_form(bot,uid,cid,p):
    kind=FORM_KINDS.get(p['action'])
    if not kind:return
    expires=p.get('form_expires');ticket=p.get('form_ticket')
    if type(expires) is not int or (expires and expires<=time.time()) or not isinstance(ticket,str) or not hmac.compare_digest(ticket,_signed(bot,b'MiniAppForm',[uid,cid,scope_id(bot,cid),kind,expires])):
        raise ValueError('Форма истекла. Откройте её заново.')


def routed_create(bot,rules,uid,cid,key,day,tx,routes):
    """One durable receipt, genuine Telegram source ID, no fake webhook or retry after unknown send."""
    from finance_business import canonical_finance_text
    from render_memory import capacity_available
    if not capacity_available():raise RuntimeError('Сервер занят')
    engine=bot.chat_engine(cid)
    if engine is None:raise RuntimeError('Движок пересылки недоступен')
    identity='web_create:'+str(uid)+':'+key
    fingerprint=hashlib.sha256(json.dumps([day,tx.currency,tx.amount_minor,tx.note],ensure_ascii=False,separators=(',',':')).encode()).hexdigest()
    with rules.connection(cid) as db:
        created=db.execute('INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO NOTHING',(identity,json.dumps({'fingerprint':fingerprint,'mid':0}))).rowcount
        receipt=json.loads(db.execute('SELECT value FROM settings WHERE key=?',(identity,)).fetchone()[0])
    if receipt['fingerprint']!=fingerprint:raise ValueError('ID операции уже использован с другими данными.')
    if receipt.get('done'):return {'notice':'Операция уже принята.'}
    mid=receipt['mid']
    if not mid:
        if not created:raise ValueError('Исход отправки не подтверждён. Проверьте чат перед повтором.')
        bot.MEGA.mark_dirty()
        sent=bot.TG.call('sendMessage',{'chat_id':cid,'text':canonical_finance_text([tx])},timeout=8)
        mid=int(sent['message_id'])
        if mid<=0:raise RuntimeError('Telegram не подтвердил сообщение')
        receipt['mid']=mid
        with rules.connection(cid) as db:db.execute('UPDATE settings SET value=? WHERE key=?',(json.dumps(receipt),identity))
        bot.MEGA.mark_dirty()
    event=f'tg:{cid}:{mid}'
    bot.STORE.add_transaction(cid,event,day,tx,mid)
    bot.MEGA.mark_dirty()
    # Existing delivery claim and source UID logic handles retry without duplicate copies.
    engine.schedule({'chat':{'id':cid},'message_id':mid,'text':canonical_finance_text([tx])},(tx,),day,routes=routes)
    if hasattr(bot,'refresh_shared_peer'):bot.refresh_shared_peer(cid)
    receipt['done']=True
    with rules.connection(cid) as db:db.execute('UPDATE settings SET value=? WHERE key=?',(json.dumps(receipt),identity))
    bot.MEGA.mark_dirty()
    return {'notice':'Операция сохранена. Пересылка запущена; итог доставки проверяйте в чатах.'}


def reminder_api(bot,uid,cid,p):
    import reminder_bridge as bridge
    import urllib.request
    if not bridge.configured():raise ValueError('Сервер напоминаний не настроен')
    action=p['action'];body={'chat':scope_id(bot,cid),'user':uid,'action':action,'targets_allowed':[x['id'] for x in bridge.target_scope(bot,cid,uid)]}
    for k in ('id','revision','text','interval','start_date','end_date','start_hour','end_hour','targets','targets_revision','settings_revision','enabled','state','request_id','page','status','minutes'):
        if k in p:body[k]=p[k]
    req=urllib.request.Request(bridge.URL+'/v1/web-reminder',data=json.dumps(body,ensure_ascii=False).encode(),headers={'Content-Type':'application/json','Authorization':'Bearer '+bridge.KEY},method='POST')
    from fast_engine import request_timeout
    try:
        with urllib.request.urlopen(req,timeout=request_timeout('reminder_request',default=8)) as response:result=json.load(response)
    except __import__('urllib.error',fromlist=['HTTPError']).HTTPError as exc:
        if exc.code==404:raise ValueError('Обновите отдельный сервер Napominalka.') from None
        if exc.code in (400,409):
            try:code=json.loads(exc.read(4096)).get('error')
            except Exception:code=None
            reasons={'key':'Неверный ID напоминания. Обновите сервер Napominalka.','revision':'Настройки напоминания изменились. Обновите список.','target revision':'Получатели изменились. Обновите список.','targets':'Проверьте получателей напоминания.','target scope':'Получатель недоступен.','schedule':'Укажите действующее расписание и активного получателя.','expired schedule':'Срок расписания истёк. Измените дату окончания.','fields':'Проверьте текст и даты расписания.','number':'Проверьте интервал и часы.','date':'Проверьте дату.'}
            bot.LOG.warning('REMINDER edit rejected action=%s chat=%s code=%s',action,cid,code if code in reasons else 'unknown')
            raise ValueError(reasons.get(code,'Напоминание изменилось или параметры неверны. Обновите список.')) from None
        raise RuntimeError('Сервер напоминаний недоступен') from None
    if not isinstance(result,dict) or not result.get('ok'):raise RuntimeError('Ответ напоминалки не подтверждён')
    return result


def restore_reminders_remote(bot,uid,cid,source,*,apply):
    """Owner-authorized, physical chat scope; the separate dispatcher key selects the process."""
    import reminder_bridge as bridge
    import urllib.request, urllib.error
    if not bridge.configured():raise ValueError('Напоминалка не настроена. Замена напоминаний невозможна.')
    data=json.loads(source.read_text(encoding='utf8'))
    if data.get('chat_id')!=cid:raise ValueError('Другой ID напоминаний в архиве.')
    allowed={x['id'] for x in bridge.target_scope(bot,cid,uid)}|{cid}
    from mini_migration import normalize_reminder_targets
    events,normalization=normalize_reminder_targets(data,allowed)
    body={'chat':cid,'user':uid,'action':'reminder_restore_apply' if apply else 'reminder_restore_check','targets_allowed':sorted(allowed),'events':events}
    wire=json.dumps(body,ensure_ascii=False,separators=(',',':')).encode()
    if len(wire)>2*1024*1024:raise ValueError('Напоминания превышают 2 МБ: нужен офлайн-комплект.')
    req=urllib.request.Request(bridge.URL+'/v1/web-reminder',data=wire,headers={'Content-Type':'application/json','Authorization':'Bearer '+bridge.KEY},method='POST')
    try:
        with urllib.request.urlopen(req,timeout=20) as response:result=json.load(response)
    except urllib.error.HTTPError as exc:
        raise ValueError('Napominalka не подтвердила восстановление (HTTP '+str(exc.code)+'). Проверьте версию 2.7.66, область чата и получателей.') from None
    except (OSError,ValueError) as exc:raise RuntimeError('Связь с Napominalka не подтверждена.') from None
    if not isinstance(result,dict) or not result.get('ok') or result.get('chat')!=cid or result.get('mode')!='auto' or result.get('restore_version')!=1:raise RuntimeError('Napominalka не подтвердила ID и контур.')
    return {**result,'normalization':normalization}


def google_report_period(gm,p,today):
    """Manual report range, independent of the automatic Thu–Wed sheets."""
    kind=p.get('kind');day=_day(p.get('report_day') or p.get('day') or today)
    if kind=='custom':a,b=_day(p.get('start')),_day(p.get('end'))
    elif kind=='weekday':
        first=_integer(p.get('week_start'),0,6);last=_integer(p.get('week_end'),0,6)
        d=date.fromisoformat(day);a=d-timedelta(days=(d.weekday()-first)%7)
        b=(a+timedelta(days=(last-first)%7)).isoformat();a=a.isoformat()
    elif kind in ('day','today','yesterday','week','thu','month','prev_month','all'):
        a,b=gm.gs.period('day',day) if kind=='day' else gm.choose(kind,day)
    else:raise ValueError('Неизвестный период')
    if a>b:raise ValueError('Неверный период')
    if kind!='all':_day(a);_day(b)
    return kind,day,a,b


def google_extra(bot,cid,uid,action,p):
    import google_menu as gm
    if cid!=uid:raise PermissionError('Google доступен в личном чате.')
    if action=='google_display':
        key=p.get('key');value=p.get('value');week=p.get('week')
        bot.STORE.set_google_display(cid,key,value,week);bot.MEGA.mark_dirty();return {'notice':'Настройка Google сохранена.'}
    if action=='google_check':
        lane=_integer(p.get('lane'),1,2);sid=gm.target(bot,cid,lane)
        if not sid:raise ValueError('Сначала подключите таблицу.')
        gm._run(bot,cid,lambda:gm.gs.Client().verify(sid),'Доступ Google подтверждён.',lane=lane)
        return {'notice':'Проверка запущена. Результат будет отправлен в чат.'}
    if action=='google_connect_begin':
        if is_owner(bot,uid):raise PermissionError('Таблица владельца закреплена в Mini App.')
        import secrets
        if not gm.gs.service_email():raise ValueError('Google не настроен системным владельцем.')
        code='Pereprava-'+secrets.token_hex(5);expires=int(time.time())+gm.CONNECT_TTL
        previous=bot.tenant_rules(cid).get_setting(cid,gm.KEY,'')
        return {'code':code,'email':gm.gs.service_email(),'expires':expires,'previous':previous,'ticket':_signed(bot,b'MiniGoogle',[uid,code,expires,previous])}
    if action=='google_connect_finish':
        if is_owner(bot,uid):raise PermissionError('Таблица владельца закреплена в Mini App.')
        code=p.get('code');expires=p.get('expires');ticket=p.get('ticket');previous=p.get('previous')
        if not isinstance(previous,str) or not isinstance(code,str) or not re.fullmatch('Pereprava-[0-9a-f]{10}',code) or type(expires) is not int or expires<=time.time() or not isinstance(ticket,str) or not hmac.compare_digest(ticket,_signed(bot,b'MiniGoogle',[uid,code,expires,previous])):raise ValueError('Код подключения истёк.')
        sid=gm.gs.sheet_id(p.get('link',''))
        if gm.owner_reserved(sid):raise ValueError('Таблица владельца зарезервирована.')
        gm.gs.Client().verify(sid,code)
        rules=bot.tenant_rules(cid)
        with rules.connection(cid) as db:
            db.execute('BEGIN IMMEDIATE')
            current=db.execute('SELECT value FROM settings WHERE key=?',(gm.KEY,)).fetchone()
            if (current[0] if current else '')!=previous:raise ValueError('Привязка изменилась. Начните подключение заново.')
            db.execute('INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',(gm.KEY,sid))
        bot.MEGA.mark_dirty();return {'notice':'Таблица подключена.'}
    if action=='google_disconnect':
        if is_owner(bot,uid):raise PermissionError('Таблица владельца закреплена в Mini App.')
        if cid in gm.JOBS or cid in gm.PERIOD_JOBS:raise ValueError('Дождитесь завершения запроса Google.')
        bot.tenant_rules(cid).set_setting(cid,gm.KEY,'');bot.MEGA.mark_dirty();return {'notice':'Таблица отключена.'}
    if action=='google_repair':
        if not gm.mode_enabled(bot,cid,2):raise ValueError('Режим 2 выключен.')
        sid=gm.target(bot,cid,2);start=gm.gs.period('thu',_day(p.get('day') or bot.today()))[0]
        if not sid:raise ValueError('Сначала подключите таблицу.')
        from google_weekly import repair_week
        try:links=repair_week(gm.gs.Client(),bot.STORE,cid,sid,start,lambda:gm.mode_guard(bot,cid,sid,2),gm.auto.scope_for(bot,cid))
        except gm.gs.GoogleError as exc:raise ValueError(str(exc)) from None
        return {'notice':'Неделя проверена и обновлена. Если требовалось восстановление, старый лист сохранён в архиве.','url':links[0]}
    if action=='google_period':
        if not gm.mode_enabled(bot,cid,2):raise ValueError('Режим 2 выключен.')
        sid=gm.target(bot,cid,2)
        if not sid:raise ValueError('Сначала подключите таблицу.')
        kind,day,a,b=google_report_period(gm,p,bot.today())
        if kind in ('day','weekday'):kind='custom'
        style=_integer(p.get('style',0),0,20)
        if style:
            import google_visual
            guard=lambda:gm.mode_guard(bot,cid,sid,2)
            try:
                link=google_visual.publish(gm.gs.Client(),bot.STORE,cid,sid,gm.auto.scope_for(bot,cid),kind,a,b,style,guard,bot.today())
            except gm.gs.GoogleError as exc:raise ValueError(str(exc)) from None
            bot.STORE.set_mode2_display(cid,'style',style);bot.MEGA.mark_dirty()
            return {'notice':'Тест '+str(style)+' · лист обновлён.','url':link}
        if 'style' in p:bot.STORE.set_mode2_display(cid,'style',0);bot.MEGA.mark_dirty()
        def job():
            from google_weekly import sync_period
            from contextlib import closing
            lo,hi=a,b
            if kind=='all':
                with closing(bot.STORE.connect(cid)) as db:lo,hi=db.execute('SELECT MIN(day_key),MAX(day_key) FROM ledger').fetchone()
                lo,hi=lo or day,hi or day
            guard=lambda:gm.mode_guard(bot,cid,sid,2)
            guard();return '\n'.join(sync_period(gm.gs.Client(),bot.STORE,cid,sid,lo,hi,guard,gm.auto.scope_for(bot,cid),weekly=kind=='thu',all_data=kind=='all'))
        gm._run(bot,cid,job,'Режим 2 · лист обновлён.',lane=2);return {'notice':'Запрос Google запущен. Ссылка будет в чате.'}
    raise ValueError('Неизвестное действие')

def _restore_root(bot):
    from pathlib import Path
    root=Path(bot.STORE.root)/'_mini_restore';root.mkdir(mode=0o700,exist_ok=True);return root


# In-flight verification is distinct from a verified, unclaimed upload.
# Guard the registry and stage cleanup with the same mutex as restore claims.
_UPLOAD_CHECKS=set()


def _clear_restore_checks(root,uid,cid):
    import shutil
    pattern=re.compile(rf'{uid}_{cid}_[0-9a-f]{{32}}')
    removed=0
    for old in root.glob(f'{uid}_{cid}_*'):
        if not pattern.fullmatch(old.name) or not old.is_dir() or old.is_symlink():continue
        shutil.rmtree(old);removed+=1
    return removed


def _check_upload_idle(bot,root,uid,cid):
    if restore_scope_busy(bot,cid):raise ValueError('Восстановление уже выполняется. Дождитесь завершения.')
    key=(str(root.resolve()),uid,cid)
    if key in _UPLOAD_CHECKS:raise ValueError('Проверка архива ещё выполняется. Дождитесь её завершения.')
    return key


def cancel_restore_checks(bot,uid,cid):
    if not restore_access(bot,uid,cid):raise PermissionError('Нет прав восстановления.')
    root=_restore_root(bot)
    with bot.RESTORE_MUTEX:
        _check_upload_idle(bot,root,uid,cid)
        removed=_clear_restore_checks(root,uid,cid)
    return {'cancelled':removed,'notice':f'Отменено проверок: {removed}. Финансовые данные не изменены.'}


def restore_access(bot,uid,cid):
    return (allowed(bot,uid,cid) and base_manager(bot,uid,cid)) or (is_owner(bot,uid) and hasattr(bot,'system_owner_ids') and cid in bot.system_owner_ids())


def directive_owner(bot,uid,cid):
    # A configured system owner may restore the whole system from any
    # authorized working chat. Ordinary tenants/group admins cannot.
    return type(uid) is int and uid>0 and bool(bot.OWNER_ID) and is_owner(bot,uid) and (cid==uid or (allowed(bot,uid,cid) and base_manager(bot,uid,cid)))


def restore_preview(bot,uid,cid,token,source):
    """Verify a compact business ZIP on disk; never install arbitrary uploaded files."""
    import shutil, zipfile
    from pathlib import Path
    from contextlib import closing
    import restore
    from render_memory import capacity_available
    if not capacity_available():raise RuntimeError('Сервер занят')
    stage=source.parent;out=stage/'verified'
    try:
        with zipfile.ZipFile(source) as z:
            if sum(x.file_size for x in z.infolist())>128*1024*1024:raise ValueError('Распакованный архив превышает 128 МиБ.')
            if 'manifest.json' not in z.namelist() or z.getinfo('manifest.json').file_size>2*1024*1024:raise ValueError('Нужен бизнес-ZIP Переправы.')
            manifest=json.loads(z.read('manifest.json'))
            if manifest.get('kind')!='pereprava_business_v2':raise ValueError('Нужен компактный бизнес-ZIP Переправы.')
            ids=manifest.get('chat_ids',[])
            if not isinstance(ids,list) or any(type(i) is not int or not i or abs(i)>=2**52 for i in ids):raise ValueError('Некорректные ID чатов в архиве.')
            direct=directive_owner(bot,uid,cid)
            if not direct and any(not restore_access(bot,uid,i) for i in ids):raise PermissionError('В архиве есть чужие чаты. Директивное восстановление доступно владельцу системы.')
        count=restore.import_full(source,out)
        finance=out/f'chat_{cid}'/'finance.sqlite3'
        records=0;linked=False
        if finance.is_file():
            with closing(restore.ro_sqlite(finance)) as db:
                records=db.execute('SELECT COUNT(*) FROM ledger').fetchone()[0]
                linked=bool(db.execute("SELECT 1 FROM ledger WHERE origin_chat_id IS NOT NULL OR event_key LIKE 'fwd:%' LIMIT 1").fetchone())
        selected_records=records;selected_modules=len(list((out/f'chat_{cid}').glob('*.sqlite3')))
        # Telegram-linked history requires whole-system coordinated recovery, not an in-place finance swap.
        with closing(bot.STORE.connect(cid)) as db:
            local_linked=bool(db.execute("SELECT 1 FROM ledger WHERE origin_chat_id IS NOT NULL OR event_key LIKE 'fwd:%' LIMIT 1").fetchone())
        archived_routes=out/f'chat_{cid}'/'forwarding.sqlite3'
        archived_linked=False
        if archived_routes.is_file():
            with closing(restore.ro_sqlite(archived_routes)) as db:
                archived_linked=bool(db.execute('SELECT 1 FROM deliveries LIMIT 1').fetchone() or db.execute('SELECT 1 FROM routes WHERE normal_enabled=1 OR finance_enabled=1 LIMIT 1').fetchone())
        for f in out.glob('chat_*/forwarding.sqlite3'):
            with closing(restore.ro_sqlite(f)) as db:
                if db.execute('SELECT 1 FROM routes WHERE dest_chat=? AND (normal_enabled=1 OR finance_enabled=1) LIMIT 1',(cid,)).fetchone() or db.execute('SELECT 1 FROM deliveries WHERE dest_chat=? LIMIT 1',(cid,)).fetchone():archived_linked=True
        eligible=finance.is_file() and cid==uid and scope_id(bot,cid)==cid and not (hasattr(bot,'shared_peer') and bot.shared_peer() and cid==bot.OWNER_ID) and not linked and not local_linked and not archived_linked and not _has_routes(bot,cid)
        archive_chats=[];sqlite_modules=0;reminder_chats=len(list(out.glob('reminders/chat_*.json')))
        from mini_migration import source_catalog
        titles=source_catalog(out) if direct else {}
        if direct:
            records=0
            for folder in sorted(out.glob('chat_*')):
                files=list(folder.glob('*.sqlite3'));n=0
                if (folder/'finance.sqlite3').is_file():
                    with closing(restore.ro_sqlite(folder/'finance.sqlite3')) as db:n=db.execute('SELECT COUNT(*) FROM ledger').fetchone()[0]
                route_count=0
                if (folder/'forwarding.sqlite3').is_file():
                    with closing(restore.ro_sqlite(folder/'forwarding.sqlite3')) as db:route_count=db.execute('SELECT COUNT(*) FROM routes WHERE normal_enabled=1 OR finance_enabled=1').fetchone()[0]
                if files:archive_chats.append({'id':folder.name[5:],'title':titles.get(int(folder.name[5:]),'Чат '+folder.name[5:]),'records':n,'modules':sorted(f.stem for f in files),'reminders':(out/'reminders'/f'{folder.name}.json').is_file(),'active_routes':route_count})
                records+=n;sqlite_modules+=len(files)
            listed={x['id'] for x in archive_chats}
            for f in sorted((out/'reminders').glob('chat_*.json')):
                key=f.stem[5:]
                if key not in listed:archive_chats.append({'id':key,'title':titles.get(int(key),'Чат '+key),'records':0,'modules':[],'reminders':True})
        archive_digest=bot._file_sha256(source)
        digest=bot._file_sha256(finance) if finance.is_file() else archive_digest;expires=int(time.time())+bot.STORE.timers(cid)['restore']
        # Original compact archive remains staged only until confirmation or expiration.
        finance_exists=finance.is_file()
        selected_reminders_present=(out/'reminders'/f'chat_{cid}.json').is_file()
        if finance_exists:finance.rename(stage/'finance.sqlite3')
        shutil.rmtree(out)
        ticket=_signed(bot,b'MiniRestore',[uid,cid,scope_id(bot,cid),token,digest,expires,eligible])
        full_ticket=_signed(bot,b'MiniRestoreFull',[uid,cid,scope_id(bot,cid),token,archive_digest,expires])
        return {'token':token,'digest':digest,'expires':expires,'ticket':ticket,'eligible':eligible,'records':records,'modules':count,'archive_digest':archive_digest,'full_ticket':full_ticket,'direct_allowed':direct,'selected_allowed':bool(direct and finance_exists and scope_id(bot,cid)==cid and not (hasattr(bot,'shared_peer') and bot.shared_peer() and cid==bot.OWNER_ID)),'mapping_allowed':bool(direct and scope_id(bot,cid)==cid and not (hasattr(bot,'shared_peer') and bot.shared_peer() and cid==bot.OWNER_ID)), 'selected_records':selected_records,'selected_modules':selected_modules,'selected_chat':str(cid),'selected_reminders_present':selected_reminders_present,'archive_chats':archive_chats,'sqlite_modules':sqlite_modules,'reminder_chats':reminder_chats,'chat_count':len(ids),'chat_ids':[str(i) for i in ids] if direct else [],'notice':('Архив проверен. Выберите исходный чат для переноса или явно подтвердите восстановление всех исходных ID.' if direct else 'Архив проверен. Можно подготовить полный комплект для остановленных серверов.')}

    except BaseException:
        shutil.rmtree(stage,ignore_errors=True);raise


def _has_routes(bot,cid):
    if not bot.OWNER_ID:return False
    rules=bot.system_routes()
    if rules.routes_fast(cid):return True
    path=rules._path(cid)
    if path.is_file():
        import sqlite3
        from contextlib import closing
        with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True)) as db:
            if db.execute('SELECT 1 FROM deliveries LIMIT 1').fetchone():return True
    # Existing inbound route also requires coordinated recovery.
    for item in rules.known_chats():
        src=int(item['chat_id'])
        if any(int(r['dest_chat'])==cid for r in rules.routes_fast(src)):return True
    return False


def legacy_restore_preview(bot,uid,cid,token,source,filename):
    """Same bounded unpack/inspect as the ordinary bot; no database writes."""
    import restore, shutil
    stage=source.parent
    scope=scope_id(bot,cid)
    all_allowed=cid==uid and is_owner(bot,uid)
    try:
        path,kind=restore.unpack(source,filename,stage)
        source.unlink()
        path.rename(stage/'legacy.db')
        path=stage/'legacy.db'
        preview=restore.inspect(path,kind,scope,is_owner(bot,uid))
        digest=bot._file_sha256(path)
        expires=int(time.time())+max(1,bot.STORE.timers(cid)['restore'] or 180)
        ticket=_signed(bot,b'MiniLegacyRestore',[uid,cid,scope,token,digest,kind,expires,all_allowed])
        return {'legacy':True,'token':token,'digest':digest,'kind':kind,'expires':expires,'ticket':ticket,
                'all_allowed':all_allowed,'map_allowed':bool(is_owner(bot,uid) and preview['kind']=='старый архив bot_state (финансы)'),
                'records':preview['records'],'zero_records':preview['zero_records'],
                'chats':[str(x) for x in preview['chats']], 'notice':preview['kind']+' · записи будут добавлены без удаления существующих.'}
    except BaseException:
        shutil.rmtree(stage,ignore_errors=True);raise


def legacy_restore_action(bot,uid,cid,p):
    import restore, shutil
    scope=scope_id(bot,cid)
    token,digest,kind,expires,ticket,all_allowed=(p.get(k) for k in ('token','digest','kind','expires','ticket','all_allowed'))
    if (not isinstance(token,str) or not re.fullmatch('[0-9a-f]{32}',token) or not isinstance(digest,str) or not re.fullmatch('[0-9a-f]{64}',digest)
        or kind not in ('sqlite','csv') or type(expires) is not int or type(all_allowed) is not bool or not isinstance(ticket,str)
        or not hmac.compare_digest(ticket,_signed(bot,b'MiniLegacyRestore',[uid,cid,scope,token,digest,kind,expires,all_allowed]))):raise ValueError('Неверное подтверждение архива.')
    root=_restore_root(bot);stage=root/f'{uid}_{cid}_{token}'
    if p['action']=='legacy_restore_cancel':shutil.rmtree(stage,ignore_errors=True);return {'notice':'Восстановление отменено.'}
    if expires<=time.time():raise ValueError('Подтверждение истекло. Загрузите архив заново.')
    mode=p.get('scope','current')
    if mode not in ('current','all','mapped') or (mode=='all' and not (all_allowed and cid==uid and is_owner(bot,uid))):raise PermissionError('Нет доступа ко всему архиву.')
    source_cid=None
    if mode=='mapped':
        value=p.get('source_chat')
        if not is_owner(bot,uid) or not isinstance(value,str) or not re.fullmatch(r'-?[1-9][0-9]{0,18}',value):raise PermissionError('Недоступный исходный чат.')
        source_cid=int(value)
    claimed=root/f'legacy_{uid}_{cid}_{token}'
    with bot.RESTORE_MUTEX:
        if bot.RESTORE_BUSY or bot.RESTORE_ACTIVE_JOBS:raise RuntimeError('Восстановление уже выполняется.')
        try:stage.rename(claimed)
        except OSError:raise ValueError('Архив уже использован или удалён.') from None
        bot.RESTORE_BUSY.add(cid);bot.RESTORE_ACTIVE_JOBS[cid]={'scope':mode}
    try:
        path=claimed/'legacy.db'
        if bot._file_sha256(path)!=digest:raise ValueError('Файл изменился.')
        outcome=restore.perform(bot.STORE.physical_storage(),path,kind,scope,mode=='all',source_cid=source_cid)
        bot.tenant_rules(uid).refresh_historical()
        import mini_recovery
        state=mini_recovery.request_snapshot(bot)
        return {'mega_snapshot':state,'notice':f'Добавлено: {outcome["inserted"]}; нулевых: {outcome["zero"]}; пропущено дублей: {outcome["skipped"]}. Существующие записи сохранены.'+mini_recovery.snapshot_notice(state), 'records':outcome['total']}
    finally:
        shutil.rmtree(claimed,ignore_errors=True)
        with bot.RESTORE_MUTEX:
            bot.RESTORE_BUSY.discard(cid);bot.RESTORE_ACTIVE_JOBS.pop(cid,None)


def web_restore_action(bot,uid,cid,p):
    import shutil, tempfile
    from pathlib import Path
    from contextlib import closing
    from critical_sql import BUSINESS_TABLES,_ident
    from critical_recovery import rebuild_finance
    import restore
    token=p.get('token');digest=p.get('digest');expires=p.get('expires');ticket=p.get('ticket');eligible=p.get('eligible')
    if not isinstance(token,str) or not re.fullmatch('[0-9a-f]{32}',token) or not isinstance(digest,str) or not re.fullmatch('[0-9a-f]{64}',digest) or type(expires) is not int or type(eligible) is not bool or not isinstance(ticket,str) or not hmac.compare_digest(ticket,_signed(bot,b'MiniRestore',[uid,cid,scope_id(bot,cid),token,digest,expires,eligible])):raise ValueError('Неверное подтверждение архива.')
    root=_restore_root(bot);stage=root/f'{uid}_{cid}_{token}'
    if p['action']=='restore_cancel':shutil.rmtree(stage,ignore_errors=True);return {'notice':'Восстановление отменено.'}
    if p['action'] in ('restore_prepare','restore_direct','restore_direct_selected'):
        import zipfile
        archive_digest=p.get('archive_digest');full_ticket=p.get('full_ticket')
        if expires<=time.time() or not isinstance(archive_digest,str) or not re.fullmatch('[0-9a-f]{64}',archive_digest) or not isinstance(full_ticket,str) or not hmac.compare_digest(full_ticket,_signed(bot,b'MiniRestoreFull',[uid,cid,scope_id(bot,cid),token,archive_digest,expires])):raise ValueError('Подтверждение архива истекло.')
        if p['action'] in ('restore_direct','restore_direct_selected'):
            if not directive_owner(bot,uid,cid):raise PermissionError('Директивное восстановление доступно только владельцу системы.')
            if p['action']=='restore_direct_selected':
                source_chat=p.get('source_chat',str(cid))
                if not isinstance(source_chat,str) or not re.fullmatch(r'-?[1-9][0-9]{0,15}',source_chat) or abs(int(source_chat))>=2**52:raise ValueError('Выберите исходный чат архива.')
                return directive_restore(bot,uid,cid,stage,archive_digest,token,selected_only=True,source_chat=int(source_chat),selected_modules=p.get('restore_modules'))
            return directive_restore(bot,uid,cid,stage,archive_digest,token)
        claimed=root/f'prepare_{uid}_{cid}_{token}'
        try:stage.rename(claimed)
        except OSError:raise ValueError('Архив уже использован или удалён.') from None
        try:
            source=claimed/'upload.zip'
            if bot._file_sha256(source)!=archive_digest:raise ValueError('Архив изменился.')
            with zipfile.ZipFile(source) as z:
                ids=json.loads(z.read('manifest.json'))['chat_ids']
                if not directive_owner(bot,uid,cid) and any(not restore_access(bot,uid,i) for i in ids):raise PermissionError('Доступ к чатам изменился.')
            out=claimed/'install';report=restore.prepare_install(source,out)
            bundle=claimed/'install.zip'
            with zipfile.ZipFile(bundle,'w',zipfile.ZIP_DEFLATED,compresslevel=4) as z:
                for f in sorted(out.rglob('*')):
                    if f.is_file():z.write(f,f.relative_to(out).as_posix())
            if bundle.stat().st_size>48*1024*1024:raise ValueError('Комплект превышает лимит Telegram.')
            ack=bot.TG.send_document_from_path(uid,'Pereprava_offline_restore.zip',bundle,caption='Подготовленные базы для обоих серверов. Текущие базы не изменены.')
            if not isinstance(ack,dict) or not ack.get('message_id'):raise RuntimeError('Telegram не подтвердил отправку.')
            return {'notice':'Комплект отправлен в личный Telegram. Действующие базы не изменены.','report':report}
        finally:shutil.rmtree(claimed,ignore_errors=True)
    if expires<=time.time() or not eligible or cid!=uid or p.get('scope')!='finance':raise ValueError('Истёк срок или восстановление требует остановленного сервера.')
    claimed=root/f'apply_{uid}_{cid}_{token}'
    with bot.RESTORE_MUTEX:
        if cid in bot.RESTORE_BUSY:raise RuntimeError('Восстановление уже выполняется')
        try:stage.rename(claimed)
        except OSError:raise ValueError('Архив уже использован или удалён.') from None
        bot.RESTORE_BUSY.add(cid)
    try:
        source=claimed/'finance.sqlite3'
        if bot._file_sha256(source)!=digest:raise ValueError('Файл изменился.')
        if _has_routes(bot,cid):raise ValueError('Есть связи пересылки. Нужен остановленный сервер.')
        # Only local finance of an independent personal chat. Backup sent before changing any row.
        with closing(bot.STORE.connect(cid)) as db, closing(restore.ro_sqlite(source)) as src, tempfile.TemporaryDirectory(prefix='pre_restore_') as temp:
            ver=db.execute('PRAGMA data_version').fetchone()[0]
            if db.execute("SELECT 1 FROM ledger WHERE origin_chat_id IS NOT NULL OR event_key LIKE 'fwd:%' LIMIT 1").fetchone():raise ValueError('Есть Telegram-связи. Восстановление требует остановленного сервера.')
            backup=Path(temp)/'pre_restore.zip';restore.export_business(bot.STORE.root,backup,[cid])
            ack=bot.TG.send_document_from_path(uid,'pre_restore_business.zip',backup,caption='Резервная копия перед строгой заменой финансов')
            if not isinstance(ack,dict) or not ack.get('message_id'):raise RuntimeError('Telegram не подтвердил резервную копию')
            if _has_routes(bot,cid):raise ValueError('Связи пересылки изменились.')
            db.execute('BEGIN IMMEDIATE')
            try:
                if db.execute('PRAGMA data_version').fetchone()[0]!=ver:raise ValueError('Данные изменились после копии. Загрузите архив заново.')
                # Only known table names/columns from the local trusted schema. No source SQL executes in live DB.
                tables=BUSINESS_TABLES['finance'];order=['categories','category_keywords','currency_history','ledger',*[t for t in tables if t not in ('categories','category_keywords','currency_history','ledger')]]
                for t in reversed(order):db.execute('DELETE FROM '+_ident(t))
                for t in order:
                    cols=[x[1] for x in db.execute('PRAGMA table_info('+_ident(t)+')')]
                    source_cols=[x[1] for x in src.execute('PRAGMA table_info('+_ident(t)+')')]
                    if set(cols)!=set(source_cols):raise ValueError('Схема архива отличается. Нужна офлайн-миграция.')
                    names=','.join(_ident(c) for c in cols)
                    db.executemany('INSERT INTO '+_ident(t)+'('+names+') VALUES('+','.join('?' for _ in cols)+')',src.execute('SELECT '+names+' FROM '+_ident(t)))
                rebuild_finance(db)
                if db.execute('PRAGMA foreign_key_check').fetchone():raise ValueError('Нарушены связи базы.')
                db.execute('COMMIT')
            except BaseException:
                if db.in_transaction:db.execute('ROLLBACK')
                raise
        import mini_recovery
        state=mini_recovery.request_snapshot(bot,[f'chat_{cid}/finance.sqlite3'])
        return {'mega_snapshot':state,'notice':'Финансы строго заменены. Настройки, пересылка и напоминания не изменены.'+mini_recovery.snapshot_notice(state)}
    finally:
        shutil.rmtree(claimed,ignore_errors=True)
        with bot.RESTORE_MUTEX:bot.RESTORE_BUSY.discard(cid)

def directive_restore(bot,uid,cid,stage,digest,token,*,selected_only=False,source_chat=None,selected_modules=None):
    """Administrator-confirmed, scoped replacement of local business tables.

    Original physical chat IDs are retained. Never install SQL/schema from an
    upload into live files. For a selected chat only, restore delegated reminders via the authenticated dispatcher.
    All target writes are reserved and validated before the first commit.
    """
    import shutil, zipfile
    from pathlib import Path
    from contextlib import ExitStack, closing
    from critical_sql import BUSINESS_TABLES,_ident
    from critical_recovery import rebuild_finance
    import restore
    if not directive_owner(bot,uid,cid):raise PermissionError('Только владелец системы.')
    if selected_only and (scope_id(bot,cid)!=cid or (hasattr(bot,'shared_peer') and bot.shared_peer() and cid==bot.OWNER_ID)):raise ValueError('Общий контур: используйте комплект восстановления двух серверов.')
    claimed=_restore_root(bot)/f'direct_{uid}_{cid}_{token}'
    with bot.RESTORE_MUTEX:
        if bot.RESTORE_BUSY or getattr(bot,'RESTORE_ACTIVE_JOBS',{}):raise RuntimeError('Восстановление уже выполняется.')
        try:stage.rename(claimed)
        except OSError:raise ValueError('Архив уже использован или удалён.') from None
        bot.RESTORE_BUSY.add(cid);bot.RESTORE_ACTIVE_JOBS[cid]={'scope':'all'}
    source_chat=cid if source_chat is None else source_chat
    mapped=selected_only and source_chat!=cid
    migration_report={'skipped_routes':0,'disabled_routes':0}
    phase='verify_archive';commit_started=False;retry_stage=False;current_module=''
    bot.LOG.info('RESTORE begin source=%s target=%s selected=%s',source_chat,cid,selected_only)
    committed=0;backup_sent=False;backup_path=None;restored_records=0;restored_chat_rows={}
    try:
        source=claimed/'upload.zip'
        if bot._file_sha256(source)!=digest:raise ValueError('Архив изменился.')
        with zipfile.ZipFile(source) as z:
            manifest=json.loads(z.read('manifest.json'))
            ids=manifest['chat_ids']
        out=claimed/'verified_all';restore.import_full(source,out)
        if selected_only and source_chat not in ids:raise ValueError('В архиве нет финансовой базы выбранного исходного чата.')
        if selected_only and selected_modules is not None:
            if not isinstance(selected_modules,list) or not selected_modules or any(not isinstance(x,str) or x not in ('finance','forwarding','ui','reminders') for x in selected_modules) or len(set(selected_modules))!=len(selected_modules):raise ValueError('Выберите бизнес-модули для замены.')
        elif selected_only and not (out/f'chat_{source_chat}'/'finance.sqlite3').is_file():raise ValueError('В архиве нет финансовой базы выбранного исходного чата.')
        modules=sorted((out/f'chat_{source_chat}').glob('*.sqlite3') if selected_only else out.glob('chat_*/*.sqlite3'))
        reminder_source=out/'reminders'/f'chat_{source_chat}.json'
        restore_reminders=selected_only and reminder_source.is_file()
        if selected_only and selected_modules is not None:
            available={f.stem for f in modules}|({'reminders'} if restore_reminders else set())
            if not set(selected_modules)<=available:raise ValueError('Выбранный модуль отсутствует в архиве.')
            modules=[f for f in modules if f.stem in selected_modules]
            restore_reminders=restore_reminders and 'reminders' in selected_modules
        phase='prepare_reminders'
        if mapped and restore_reminders:
            from mini_migration import reminder_file
            reminder_source=reminder_file(reminder_source,claimed/'mapped_reminders'/f'chat_{cid}.json',source_chat,cid)
        reminder_result=None;reminder_error=''
        if restore_reminders:
            # No remote calls inside a local SQLite transaction. Fail before local writes on unsupported bridge.
            phase='reminder_preflight'
            restore_reminders_remote(bot,uid,cid,reminder_source,apply=False)
        if not modules and not restore_reminders:raise ValueError('В архиве нет выбранных модулей.')
        if len(modules)>100:raise ValueError('Более 100 модулей: используйте полный офлайн-комплект.')
        phase='prepare_local'
        raw=bot.STORE.physical_storage();rules=bot.system_routes()
        # Only affected existing chat IDs are backed up; unrelated chats are untouched.
        def destination(f):return cid if selected_only else int(f.parent.name[5:])
        def target_rel(f):return f'chat_{destination(f)}/{f.name}'
        live_ids={destination(f) for f in modules if (Path(raw.root)/target_rel(f)).is_file()}
        verify_forwarding=selected_only and any(f.stem=='forwarding' for f in modules)
        allowed_routes={int(x['chat_id']) for x in rules.known_chats() if rules.registered(int(x['chat_id']))} if verify_forwarding else set()
        if verify_forwarding:
            phase='verify_routes'
            allowed_routes=check_restore_route_targets(bot,uid,source_chat,cid,modules,allowed_routes)
            phase='prepare_local'
        with ExitStack() as stack:
            plans=[]
            for f in modules:
                target=destination(f);module=f.stem;current_module=module
                if int(f.parent.name[5:]) not in ids or module not in BUSINESS_TABLES:raise ValueError('Некорректная область архива.')
                db=stack.enter_context(closing(rules.connect(target) if module=='forwarding' else raw.connect(target,module)))
                src=stack.enter_context(closing(restore.ro_sqlite(f)))
                src.execute('PRAGMA trusted_schema=OFF')
                tables=BUSINESS_TABLES[module]
                # A single-chat swap must not replace the account-wide chat catalog or settings.
                if selected_only and module=='forwarding':tables=('routes','settings')
                if mapped and module=='ui':tables=('ui_preferences',)
                if mapped and module=='finance':tables=tuple(t for t in tables if t!='forward_local_overrides')+('forward_local_overrides',)
                order=([t for t in ('categories','category_keywords','currency_history','ledger') if t in tables]+[t for t in tables if t not in ('categories','category_keywords','currency_history','ledger')]) if module=='finance' else list(tables)
                columns={}
                for t in order:
                    local=[x[1] for x in db.execute('PRAGMA table_info('+_ident(t)+')')]
                    archived=[x[1] for x in src.execute('PRAGMA table_info('+_ident(t)+')')]
                    if not local or set(local)!=set(archived):raise ValueError('Схема архива отличается: '+module+'/'+t+'. Нужен офлайн-комплект.')
                    columns[t]=','.join(_ident(c) for c in local)
                db.execute('BEGIN IMMEDIATE')
                stack.callback(lambda d=db:d.rollback() if d.in_transaction else None)
                plans.append((target,module,db,src,order,columns))
            phase='backup_destination';current_module=''
            if live_ids:
                # Keep a durable local backup OUTSIDE the disposable upload stage.
                # Do not depend on Telegram/network acknowledgements to restore.
                backup_dir=Path(raw.root)/'_mini_restore_backups'
                backup_dir.mkdir(mode=0o700,exist_ok=True)
                backup=backup_dir/f'pre_restore_{int(time.time())}_{token}.zip'
                restore.export_business(raw.root,backup,live_ids)
                backup.chmod(0o600)
                with backup.open('rb') as handle:os.fsync(handle.fileno())
                fd=os.open(backup_dir,os.O_RDONLY)
                try:os.fsync(fd)
                finally:os.close(fd)
                backup_path=backup
            phase='replace_local'
            for target,module,db,src,order,columns in plans:
                current_module=module
                # A restore is not a change of server identity or a request to
                # connect an old external workbook. Preserve existing local ACL
                # settings and Google binding; new group ownership retains its
                # original archived tenant ID (never remapped to the importer).
                keep={}
                if module=='forwarding' and not selected_only:
                    keep=dict(db.execute("SELECT key,value FROM settings WHERE key IN ('additional_owner_id','unified_owner_id','tenant_owner_id','google_spreadsheet_id') OR key LIKE 'unified_actor:%' OR key GLOB 'mini_role:*' OR key GLOB 'mini_member:*' OR key GLOB 'mini_view:*' OR key IN ('mini_group:message_id','mini_group:pinned_id','mini_group:auto_operator')"))
                for t in reversed(order):
                    if selected_only and module=='forwarding' and t=='settings':
                        db.execute("DELETE FROM settings WHERE key IN ('finance_mode','forward_bot_messages')")
                    else:db.execute('DELETE FROM '+_ident(t))
                for t in order:
                    names=columns[t];n=len(list(db.execute('PRAGMA table_info('+_ident(t)+')')))
                    sql='SELECT '+names+' FROM '+_ident(t)
                    if selected_only and module=='forwarding' and t=='settings':
                        sql+=" WHERE key IN ('finance_mode','forward_bot_messages')"
                    elif module=='forwarding' and t=='settings':
                        sql+=" WHERE key NOT IN ('additional_owner_id','unified_owner_id','google_spreadsheet_id') AND key NOT LIKE 'unified_actor:%' AND key NOT GLOB 'mini_role:*' AND key NOT GLOB 'mini_member:*' AND key NOT GLOB 'mini_view:*' AND key NOT IN ('mini_group:message_id','mini_group:pinned_id','mini_group:auto_operator')"
                    rows=src.execute(sql)
                    if mapped or (verify_forwarding and t=='routes'):
                        from mini_migration import transform
                        cols=[x[1] for x in db.execute('PRAGMA table_info('+_ident(t)+')')]
                        rows=transform(t,rows,cols,source_chat,cid,allowed_routes,migration_report)
                    db.executemany('INSERT INTO '+_ident(t)+'('+names+') VALUES('+','.join('?' for _ in range(n))+')',rows)
                if keep:db.executemany('INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',keep.items())
                if module=='finance':
                    rebuild_finance(db)
                    n=db.execute('SELECT COUNT(*) FROM ledger').fetchone()[0]
                    if n!=src.execute('SELECT COUNT(*) FROM ledger').fetchone()[0]:raise ValueError('Не совпадает число финансовых записей.')
                    restored_records+=n;restored_chat_rows[str(target)]=n
                if db.execute('PRAGMA foreign_key_check').fetchone():raise ValueError('Нарушены связи базы: '+str(target)+'/'+module)
            phase='commit_local';commit_started=bool(plans)
            for _,module,db,_,_,_ in plans:
                current_module=module
                db.commit();committed+=1
        phase='after_commit';current_module=''
        # Cache invalidation is essential for historical/new groups and owner routing.
        stores=[rules]+[x.get('rules') for x in getattr(bot,'_TENANT_CONTEXTS',{}).values() if isinstance(x,dict)]
        for r in stores:
            if r is None or getattr(r,'root',None)!=raw.root:continue
            r.refresh_historical()
            for name in ('known_cache','_unregistered_cache','observed_cache','mode_cache','catalog_cache'):
                cache=getattr(r,name,None)
                if cache is not None:cache.clear()
            r._disabled_cache=None;r._account_started=None
        if hasattr(bot,'tenant_directory'):bot.tenant_directory()._cached.clear()
        import mini_recovery
        state=mini_recovery.request_snapshot(bot,[target_rel(f) for f in modules]) if modules else None
        rem=int(restore_reminders) if selected_only else len(list(out.glob('reminders/chat_*.json')))
        if selected_only and rem:
            commit_started=True
            try:reminder_result=restore_reminders_remote(bot,uid,cid,reminder_source,apply=True)
            except Exception as exc:
                bot.LOG.warning('Reminder restore not confirmed for chat %s: %s',cid,type(exc).__name__)
                reminder_error='Локальные базы заменены; замена напоминаний НЕ подтверждена. Проверьте список перед повтором.'
        transport=getattr(bot.TG,'transport',None)
        audit='not_started'
        if any(f.stem=='forwarding' for f in modules) and transport is not None and hasattr(transport,'later'):
            transport.later(0,lambda:reconcile_restore_chats(bot,uid));audit='scheduled'
        bot.LOG.info('RESTORE complete source=%s target=%s modules=%s records=%s reminder_confirmed=%s',source_chat,cid,committed,restored_records,bool(reminder_result))
        return {'notice':f'Директивно восстановлено локальных модулей: {committed}; чатов: {len({int(f.parent.name[5:]) for f in modules})}. '+(f'Перенос {source_chat} → {cid}. Старые связи с сообщениями отключены; пропущено маршрутов: {migration_report["skipped_routes"]}, отключено неизвестных: {migration_report["disabled_routes"]}.' if mapped else 'Исходные ID сохранены.')+((' Напоминания заменены; облачное сохранение ещё не подтверждено.' + (f' Объединено получателей: {reminder_result["normalization"]["merged_recipients"]}; отключено недоступных: {reminder_result["normalization"]["disabled_recipients"]}; приостановлено напоминаний без получателей: {reminder_result["normalization"]["paused_reminders"]}.' if reminder_result.get('normalization') else '')) if reminder_result else ' '+reminder_error if reminder_error else ' Напоминалка не изменена.')+(' Локальная резервная копия сохранена.' if backup_path else '')+(mini_recovery.snapshot_notice(state) if state else ''), 'mega_snapshot':state,'restored_modules':sorted({f.stem for f in modules})+(['reminders'] if reminder_result else []),'modules':committed,'records':restored_records,'chat_count':len({int(f.parent.name[5:]) for f in modules}),'restored_chat_rows':restored_chat_rows,'reminder_chats':rem,'reminder_status':'restored' if reminder_result else 'unconfirmed' if reminder_error else 'not_restored' if rem else 'not_selected' if selected_modules is not None else 'not_in_archive','reminder_records':reminder_result['records'] if reminder_result else None,'reminder_targets':reminder_result['targets'] if reminder_result else None,'reminder_normalization':reminder_result.get('normalization',{}) if reminder_result else {},'selected_chat':str(cid) if selected_only else None,'source_chat':str(source_chat) if selected_only else None,'migration_report':migration_report,'chat_audit_status':audit,'backup_sent':backup_sent,'backup_saved':bool(backup_path),'backup_name':backup_path.name if backup_path else ''}
    except Exception as exc:
        # No retry after a commit attempt, even if its acknowledgement failed.
        # Before any commit, rollbacks have run in ExitStack; keep verified upload
        # and signed ticket for correction/retry until the existing expiry.
        bot.LOG.warning('RESTORE failed source=%s target=%s phase=%s module=%s committed=%s commit_started=%s type=%s',source_chat,cid,phase,current_module,committed,commit_started,type(exc).__name__)
        if not commit_started and (claimed/'upload.zip').is_file():
            shutil.rmtree(claimed/'verified_all',ignore_errors=True)
            shutil.rmtree(claimed/'mapped_reminders',ignore_errors=True)
            try:
                claimed.rename(stage);retry_stage=True
            except OSError:pass
        context={'source':source_chat,'target':cid,'phase':phase,'module':current_module,'committed':committed,'commit_started':commit_started,'retry_archive':retry_stage}
        if commit_started:
            bot.MEGA.mark_dirty()
            error=ValueError(f'Замена прервана; подтверждено модулей: {committed}. Проверьте данные. Копия для отката: {backup_path.name if backup_path else "не требовалась"}.')
            error.restore_context=context
            raise error from exc
        exc.restore_context=context
        raise
    finally:
        if not retry_stage:shutil.rmtree(claimed,ignore_errors=True)
        with bot.RESTORE_MUTEX:
            bot.RESTORE_BUSY.discard(cid);bot.RESTORE_ACTIVE_JOBS.pop(cid,None)



def restore_uploaded_business(bot,uid,cid,token,source):
    """Compatibility upload entry point: always preview, never write live data."""
    return restore_preview(bot,uid,cid,token,source)

def _module(bot,cid,uid,action,p):
    # Services with Telegram-specific prompts retain their existing authentic workflow.
    if cid!=uid and not (cid<0 and action in ('forward','forward_set') and bot.forwarding_owner(uid)):raise PermissionError('Откройте личный чат.')
    if action=='native_picker':
        raise ValueError('Подключите группу по ID внутри приложения.')
    if action=='export':
        if not bot.export_business_archive(cid,uid):raise RuntimeError('Экспорт не выполнен')
        return {'notice':'Архив отправлен в личный чат Telegram.'}
    if action=='open_module':
        name=p.get('module')
        screens={'google':'google_home','restore':'restore','forward':'forward_home','settings':'settings','mega':'mega_home','memory':'memory'}
        if name in ('mega','memory') and not is_owner(bot,uid):raise PermissionError('Только системный владелец.')
        if name=='forward' and not bot.forwarding_owner(uid):raise PermissionError('Нет прав пересылки.')
        if name=='reminder':
            # No manufactured Telegram message/update ID. User launches the real command.
            return {'notice':'Закройте приложение и отправьте /reminders в личном чате.','command':'/reminders'}
        if name not in screens:raise ValueError('Неизвестный раздел')
        if name=='restore':bot.restore_menu_action(cid,uid,'/restore',chat_type='private')
        else:bot.set_screen(cid,screens[name])
        return {'notice':'Раздел открыт в личном чате Telegram.','close':True}
    if action=='google':
        import google_menu as gm
        links=[]
        for n in (1,2):
            try:sid=gm.target(bot,cid,n)
            except gm.gs.GoogleError:continue
            if sid:links.append({'lane':n,'url':gm.sheet_link(sid)})
        import google_visual
        import google_technical as tech
        auto_status=gm.auto.STATUS.get(int(cid),{})
        health={'all':str(auto_status.get('all',''))[:300],'week':str(auto_status.get('week',''))[:300],'tech':str(tech.STATUS.get(int(cid),'') or '')[:300],'last':str(gm.STATUS.get(int(cid),'') or '')[:300]}
        return {'status':health,'visual_styles':list(google_visual.NAMES),'visual_style':bot.STORE.mode2_style(cid),'text':_readable(gm.view(bot,cid,'google_home')[0]),'display':dict(zip(('thousands','people'),bot.STORE.google_display(cid))),'links':links,'owner':is_owner(bot,uid),'modes':[{'id':n,'enabled':gm.mode_enabled(bot,cid,n)} for n in (1,2,3)]}
    if action=='google_mode':
        import google_menu as gm
        n=_integer(p.get('mode'),1,3)
        if type(p.get('enabled')) is not bool:raise ValueError('Неверный режим')
        bot.tenant_rules(scope_id(bot,cid)).set_setting(scope_id(bot,cid),gm.MODE_KEYS[n],'1' if p['enabled'] else '0');bot.MEGA.mark_dirty();gm.auto.wake()
        return {'notice':'Режим Google сохранён.'}
    if action=='google_report':
        import google_menu as gm
        kind,day,start,end=google_report_period(gm,p,bot.today())
        if kind in ('weekday','yesterday','prev_month'):kind='custom'
        if not gm.mode_enabled(bot,cid,1):raise ValueError('Режим 1 Google выключен')
        sid=gm.target(bot,cid,1)
        if not sid:raise ValueError('Сначала подключите Google в чате')
        def job():
            gm.mode_guard(bot,cid,sid,1)
            rows=gm.gs.report_rows(bot.STORE,cid,start,end)
            title=gm.gs.period_title(start,end,kind)+' · '+gm.auto.scope_for(bot,cid)+' · Отчёт'
            gm.mode_guard(bot,cid,sid,1)
            link=gm.gs.Client().publish(sid,title,rows)
            gm.LAST_REPORT[cid]=(sid,gm.fmt_period(start,end),link)
            return link
        gm._run(bot,cid,job,'Режим 1 · отчёт создан.')
        return {'notice':'Статус и ссылка будут отправлены в личный чат.'}
    if action=='forward':
        if not bot.forwarding_owner(uid):raise PermissionError('Нет прав пересылки.')
        rules=bot.system_routes();chats=[{'id':str(x['chat_id']),'title':str(x.get('title') or x['chat_id'])[:160]} for x in rules.known_chats() if rules.registered(int(x['chat_id']))]
        src=int(p.get('source',cid));dst=int(p.get('target',0))
        pair=bot.forwarding_config_pair(src,dst) if dst and src!=dst else None
        effective=next((r for r in bot.unified_routes(src) if int(r['dest_chat'])==dst),None) if dst and src!=dst else None
        if pair and rules.registered(src) and rules.registered(dst):route=rules.get_route(*pair)
        else:route=None
        history=rules.route_history(src,dst) if dst and src!=dst else []
        return {'chats':chats,'route':route,'effective':effective,'history':history,'config_pair':[str(x) for x in pair] if pair else None,'shared_mirror':bool(dst and src!=dst and pair is None),'bot_messages':rules.get_setting(src,'forward_bot_messages','0')=='1' if rules.registered(src) else False,'primary':cid==uid and is_owner(bot,uid),'additional_owner':rules.get_setting(bot.OWNER_ID,'additional_owner_id','0') if is_owner(bot,uid) else None}
    if action=='forward_owner_set':
        if not is_owner(bot,uid) or not uid:raise PermissionError('Только системный владелец.')
        old=p.get('expected');new=p.get('owner')
        if not isinstance(old,str) or not isinstance(new,str) or not re.fullmatch(r'0|[1-9][0-9]{0,15}',new) or not re.fullmatch(r'0|[1-9][0-9]{0,15}',old) or int(new)>=2**52 or int(new)==bot.OWNER_ID:raise ValueError('Неверный Telegram ID.')
        rules=bot.system_routes()
        if not rules.compare_additional_owner(old,new):raise ValueError('Владелец изменился. Обновите раздел.')
        if old!=new and old!='0' and hasattr(bot,'PANEL_UI'):
            previous=int(old)
            from storage import BUSINESS_SCOPE
            token=BUSINESS_SCOPE.set((bot.STORE,previous,previous))
            try:
                if bot.STORE._file(previous,'ui').is_file():
                    bot._remove_edit_prompt(previous,previous);bot.STORE.clear_owner_navigation(previous,previous)
                    bot.PANEL_UI.refresh(bot.STORE,previous);bot.STORE.update_panel(previous,message_id=None,view_screen='day')
            finally:BUSINESS_SCOPE.reset(token)
        bot.MEGA.mark_dirty();return {'notice':'Дополнительный владелец сохранён.','additional_owner':new}
    if action=='forward_set':
        if not bot.forwarding_owner(uid):raise PermissionError('Нет прав пересылки.')
        rules=bot.system_routes();src=int(p['source']);dst=int(p['target']);kind=p['kind'];enabled=p['enabled']
        if kind=='bots':
            if not rules.registered(src) or type(enabled) is not bool:raise ValueError('Недоступный источник')
            rules.set_setting(src,'forward_bot_messages','1' if enabled else '0');bot.MEGA.mark_dirty();bot.LOG.info('FORWARD bot input configured src=%s enabled=%s',src,enabled);return {'notice':'Приём и пересылка сообщений от ботов сохранены.'}
        if src==dst or not rules.registered(src) or not rules.registered(dst) or kind not in ('finance','normal') or type(enabled) is not bool:raise ValueError('Недоступная связь')
        pair=bot.forwarding_config_pair(src,dst)
        if pair is None:raise ValueError('Связь общего контура работает автоматически.')
        if not all(rules.registered(x) for x in pair):raise ValueError('Недоступен основной чат общего контура.')
        rules.set_route(*pair,kind,enabled);bot.MEGA.mark_dirty()
        bot.LOG.info('FORWARD configured src=%s dst=%s storage_src=%s storage_dst=%s kind=%s enabled=%s',src,dst,*pair,kind,enabled)
        return {'notice':'Связь сохранена.'+(' Общий контур: '+str(pair[0])+' → '+str(pair[1]) if pair!=(src,dst) else '')}
    if action=='memory':
        if not is_owner(bot,uid):raise PermissionError('Только системный владелец.')
        import render_memory
        return {'text':_readable(render_memory.view(bot.MEGA.transport))}
    raise ValueError('Неизвестное действие')


# Same keyboard renderer and handlers as the three Telegram interfaces. The
# request-local capture has no persistent web state, queues or fake message IDs.
MENU_CAPTURE=ContextVar('mini_menu_capture',default=None)
MENU_ROOTS={'day','settings','business_modes','calendar','currencies','running','articles_report','reserve','month','google_home','forward_home','finance_chats','help','peer_settings','mega_home','memory'}
MENU_INPUTS={'currency_add','reserve_add','reserve_edit','reserve_list','reserve_change',
    'report_dates','report_from','report_to','report_min','report_max','report_ids',
    'category_full_add','category_full_edit','new_name','new_words','edit_name','edit_words',
    'google_people_input','google_period_input','google_link','peer_url'}
# For record mutations use native web UID/revision checks and signed delete
# tickets. Restore must use its dedicated preview/strict-replacement endpoint.
MENU_NATIVE={'✏️ Операции':'day','➕ Операция':'day','♻️ Восстановить из файла':'restore',
    '⏰ Напоминалка':'reminder','👤 Доп. владелец':'forward'}
MENU_BLOCK={'🗑 Отключить доп. владельца','✅ Удалить запись','✅ Удалить выбранное',
    '✏️ Изменить запись','📅 Изменить дату','📁 Назначить статью','🗑 Удалить запись',
    '✅ Удалить резерв','🗑 Удалить резерв'}
MENU_RESTRICTED={'restore','record_edit','record_delete_confirm','assign_category','bulk_confirm','operations','reserve_delete_confirm','forward_owner','reminder','add'}

def _menu_access(bot,uid,cid,screen):
    import forwarding_handlers as fw,google_menu as gm
    if screen in fw.SCREENS and (cid!=uid or not bot.forwarding_owner(uid)):raise PermissionError('Нет прав пересылки.')
    if (screen.startswith('mega_') or screen.startswith('peer_') or screen=='memory') and (cid!=uid or not is_owner(bot,uid)):raise PermissionError('Только системный владелец.')
    if screen in gm.SCREENS and cid!=uid:raise PermissionError('Откройте личный чат.')


def fw_screens():
    from forwarding_handlers import SCREENS
    return SCREENS

def _menu_render(bot,uid,cid,capture):
    panel=bot.STORE.panel(cid);screen=panel.get('view_screen') or 'day'
    _menu_access(bot,uid,cid,screen)
    if screen in ('interface','interface_module','keyboard','keyboard_module','operation_style','operation_display','op_style','keyboard_home','keyboard_settings','interface_finance','interface_forward','interface_reminder'):return {'native':'settings'}
    if screen in MENU_RESTRICTED:
        # Do not reuse a pending confirmation made in another Telegram client.
        return {'native':{'restore':'restore','reminder':'reminder','forward_confirm':'forward','forward_owner':'forward','reserve_delete_confirm':'reserve','confirm':'articles'}.get(screen,'day'), 'notice':'Для этого действия используется защищённая веб-форма.'}
    capture.clear();capture['cid']=cid;bot.render(cid)
    panel=bot.STORE.panel(cid);screen=panel.get('view_screen') or 'day'
    _menu_access(bot,uid,cid,screen)
    if screen in MENU_RESTRICTED:return {'native':'day'}
    state=bot.STORE.state(cid,uid) or {};deadline=bot.STORE.state_deadline(cid,uid)
    if screen in ('confirm','forward_confirm') and state.get('action')!='web_menu_confirm':
        return {'native':'articles' if screen=='confirm' else 'forward','notice':'Начните подтверждение заново.'}
    import ui
    rows=(capture.get('markup') or {}).get('keyboard',[])
    counts=Counter(b.get('text') for row in rows for b in row)
    buttons=[]
    for row in rows:
        result=[]
        for b in row:
            label=b.get('text','')
            if not label or counts[label]!=1 or label in MENU_BLOCK or label in ui.OP_STYLE_CONTROLS or label in ui.INTERFACE_CONTROLS or label in ui.KEYBOARD_CONTROLS or any(w in label.lower() for w in ('интерфейс','клавиатур','нижняя','оформление telegram','стиль операций','отображение операций','одно окно','новое окно','полное окно','без окна')):continue
            if set(b)=={'text'}:result.append({'label':label})
            elif 'request_chat' in b and cid==uid:
                request_id=b['request_chat'].get('request_id')
                if request_id==2688 and screen=='settings':result.append({'label':label,'native':'group'})
                elif request_id==2655 and screen in fw_screens():result.append({'label':label,'native':'forward_group'})
        if result:buttons.append(result)
    if screen=='settings' and cid==uid and not any(x.get('native')=='group' for r in buttons for x in r):
        buttons.append([{'label':'Подключить свою группу по ID','native':'group'}])
    if screen=='category':buttons.append([{'label':'Управление статьями','native':'articles'}])
    if screen=='reserve_item':buttons.append([{'label':'Управление гомонковыми','native':'reserve'}])
    if screen=='forward_pair':buttons.append([{'label':'Управление маршрутами','native':'forward'}])
    content=_readable(capture.get('text',''))
    # Bind to durable panel/state, not an untrusted button label. Include text to
    # invalidate a menu when its displayed data changes. Exclude publication IDs.
    fingerprint=hashlib.sha256(json.dumps([panel,state,deadline,content,buttons],sort_keys=True,default=str,ensure_ascii=False).encode()).hexdigest()
    expires=int(time.time())+120
    if deadline:expires=min(expires,int(deadline))
    ticket=_signed(bot,b'MiniSharedMenu',[uid,cid,scope_id(bot,cid),fingerprint,expires])
    input_kind=state.get('action') if state.get('action') in MENU_INPUTS else None
    if screen in ('timer_item','forward_register'):input_kind=screen
    return {'screen':screen,'text':content,'rows':buttons,'input':input_kind,'fingerprint':fingerprint,'expires':expires,'ticket':ticket,'nonce':panel.get('web_menu_nonce',''),
        'day':panel.get('view_date') or bot.today(),'currency':panel.get('currency') or 'ARS','currencies':bot.STORE.currencies(cid) or ['ARS']}


def shared_menu(bot,uid,cid,p):
    import forwarding_handlers as fw,google_menu as gm,reminder_bridge as rb
    action=p['action'];capture={'cid':cid};token=MENU_CAPTURE.set(capture)
    try:
        if action=='menu_leave':
            # Explicit handoff: never consume a subsequent real financial input
            # as if it were a previously opened web form.
            nonce=p.get('nonce')
            if not isinstance(nonce,str) or not bot.STORE.leave_web_menu(cid,uid,nonce):raise ValueError('Меню изменилось. Обновите экран.')
            return {'notice':'Меню закрыто.'}
        if action=='menu_open':
            screen=p.get('screen','day')
            if screen not in MENU_ROOTS:raise ValueError('Неизвестный раздел.')
            _menu_access(bot,uid,cid,screen)
            currency=bot.STORE.validate_currency(p.get('currency') or 'ARS')
            if currency not in (bot.STORE.currencies(cid) or ['ARS']):raise ValueError('Неизвестная валюта.')
            day=_day(p.get('day') or bot.today())
            bot._cancel_edit(cid,uid);bot.STORE.clear_state(cid,uid);bot.STORE.cancel_bulk(cid,uid)
            bot.STORE.update_panel(cid,view_date=day,currency=currency,page=0,web_menu_active=1,web_menu_nonce=secrets.token_hex(16))
            if screen=='articles_report':bot.open_articles(cid,reset=True)
            elif screen=='calendar' or screen=='month':bot.set_screen(cid,screen,menu_month=day[:7])
            else:bot.set_screen(cid,screen)
            return _menu_render(bot,uid,cid,capture)
        if not bot.STORE.panel(cid).get('web_menu_active'):raise ValueError('Откройте меню заново.')
        if bot._expire_interface(cid,uid,callback=True):
            return {**_menu_render(bot,uid,cid,capture),'notice':'Время действия истекло. Откройте действие заново.'}
        current=_menu_render(bot,uid,cid,capture)
        if 'native' in current:
            bot.STORE.leave_web_menu(cid,uid,bot.STORE.panel(cid).get('web_menu_nonce',''));return current
        if action=='menu_read':return current
        expires=p.get('expires');fingerprint=p.get('fingerprint');ticket=p.get('ticket')
        if type(expires) is not int or not time.time()<expires<=time.time()+120 or fingerprint!=current['fingerprint'] or not isinstance(ticket,str) or not hmac.compare_digest(ticket,_signed(bot,b'MiniSharedMenu',[uid,cid,scope_id(bot,cid),fingerprint,expires])):
            return {**current,'notice':'Меню изменилось или истекло. Выберите действие снова.'}
        next_nonce=secrets.token_hex(16)
        if not bot.STORE.claim_web_menu(cid,current['nonce'],next_nonce):
            return {**_menu_render(bot,uid,cid,capture),'notice':'Меню уже изменилось. Повторите выбор.'}
        chat_type='private' if cid==uid else 'group'
        if action=='menu_click':
            label=p.get('label');matched=next((x for row in current['rows'] for x in row if x['label']==label),None)
            if not matched:raise ValueError('Кнопка недоступна.')
            if matched.get('native') in ('group','forward_group'):
                # Re-render after CAS; the old ticket is already spent.
                return {**_menu_render(bot,uid,cid,capture),'group_input':matched['native']}
            if matched.get('native') or label in MENU_NATIVE:
                bot.STORE.leave_web_menu(cid,uid,next_nonce)
                return {'native':matched.get('native') or MENU_NATIVE[label]}
            if label in getattr(bot,'OWNER_SCOPE_BUTTONS',set()):
                bot.STORE.leave_web_menu(cid,uid,next_nonce)
                raise ValueError('Переключите контур на главном экране приложения.')
            if label==rb.HOME:bot.set_screen(cid,'business_modes')
            elif label==rb.FINANCE:bot.open_dashboard(cid,reset=True)
            elif label==rb.REMINDERS:
                bot.STORE.leave_web_menu(cid,uid,next_nonce);return {'native':'reminder'}
            elif fw.is_forward_caption(label) and cid==uid and bot.forwarding_owner(uid) and (current['screen'] in fw.SCREENS or label in ('🔁 Пересылка','💰 Финансы чатов')):fw.handle_forward_menu(bot,cid,uid,label)
            elif not bot.handle_menu(cid,uid,label,chat_type=chat_type):raise ValueError('Действие недоступно в этом меню.')
            if label in ('🗑 Удалить статью','🗑 Удалить связь') and bot.STORE.panel(cid).get('view_screen') in ('confirm','forward_confirm'):
                bot.STORE.set_state(cid,uid,'web_menu_confirm',timer_key='single_confirm')
            elif current['screen'] in ('confirm','forward_confirm'):
                bot.STORE.clear_state(cid,uid)
        elif action=='menu_input':
            value=p.get('value');kind=current.get('input')
            if not isinstance(value,str) or not 0<len(value)<=4000:raise ValueError('Введите допустимое значение.')
            value=value.strip()
            if p.get('group') in (True,'group') and current['screen']=='settings' and cid==uid and re.fullmatch(r'-[0-9]{5,19}',value):
                bot._user_attach_group_from_private(uid,value)
            elif p.get('group')=='forward_group' and current['screen'] in fw.SCREENS and cid==uid and bot.forwarding_owner(uid) and re.fullmatch(r'-[0-9]{5,19}',value):
                fw._register_by_id(bot,cid,value)
            elif kind=='timer_item' and re.fullmatch(r'[0-9]{1,5}',value):bot._timer_menu(cid,uid,'⏱ '+value+' сек',chat_type)
            elif kind=='forward_register' and cid==uid and bot.forwarding_owner(uid) and re.fullmatch(r'-[0-9]{5,19}',value):fw.handle_forward_menu(bot,cid,uid,value)
            elif kind and kind.startswith('google_') and cid==uid:gm.consume(bot,cid,uid,value)
            elif kind=='peer_url' and cid==uid and is_owner(bot,uid):bot.consume_peer_state(cid,uid,value)
            elif kind in MENU_INPUTS and kind in ('category_full_add','category_full_edit','new_name','new_words','edit_name','edit_words'):bot.consume_category_state(cid,uid,value)
            elif kind in MENU_INPUTS:bot.consume_finance_state(cid,uid,value)
            else:raise ValueError('Нет активного поля ввода.')
        else:raise ValueError('Неизвестное действие.')
        last=capture.get('text');result=_menu_render(bot,uid,cid,capture)
        if 'native' in result:bot.STORE.leave_web_menu(cid,uid,next_nonce)
        if last and _readable(last)!=result.get('text'):result['notice']=_readable(last)[:500]
        return result
    finally:MENU_CAPTURE.reset(token)


def full_data(bot,uid,p,cid):
    from fast_engine import TIMER_SPECS,TIMEOUT_CONTEXT
    s=bot.STORE;action=p.get('action')
    # Existing restoration gate applies to all actions including settings.
    if action.startswith('menu_'):return shared_menu(bot,uid,cid,p)
    if action=='form_begin':return form_begin(bot,uid,cid,p.get('kind'))
    check_form(bot,uid,cid,p)
    if action.startswith('reminder_'):return reminder_api(bot,uid,cid,p)
    if action in ('google_period','google_repair','google_display','google_check','google_connect_begin','google_connect_finish','google_disconnect'):return google_extra(bot,cid,uid,action,p)
    if action=='restore_apply' and (scope_id(bot,cid)!=cid or (hasattr(bot,'shared_peer') and bot.shared_peer() and cid==bot.OWNER_ID)):raise ValueError('Общий контур: используйте комплект восстановления двух серверов.')
    if action=='restore_cancel_all':return cancel_restore_checks(bot,uid,cid)
    if action in ('legacy_restore_apply','legacy_restore_cancel'):return legacy_restore_action(bot,uid,cid,p)
    if action in ('restore_apply','restore_cancel','restore_prepare','restore_direct','restore_direct_selected'):return web_restore_action(bot,uid,cid,p)
    if action in ('export','open_module','google','google_mode','google_report','forward','forward_set','forward_owner_set','native_picker','memory'):
        return _module(bot,cid,uid,action,p)
    if action=='telegram_currency':
        currency=s.validate_currency(p.get('currency','ARS'))
        if currency not in (s.currencies(cid) or ['ARS']):raise ValueError('Выберите существующую валюту')
        if s.panel(cid).get('currency')!=currency:
            s.update_panel(cid,currency=currency);bot.MEGA.mark_dirty()
        return {'notice':'Валюта ввода Telegram сохранена.'}
    if action=='settings':
        panel=s.panel(cid);values=(TIMEOUT_CONTEXT.get() or (cid,s.timers(cid)))[1]
        return {'timers':[{'key':k,'label':v[0],'value':values[k],'min':v[2],'max':v[3]} for k,v in TIMER_SPECS.items() if k not in ('ack','render')],
                'prefs':{k:bool(panel.get(k)) for k in ('spiritual_words','show_ars','operations_one_window','running_inline_balance','running_single_line')},'display':{k:panel.get(k) for k in ('operation_style','operation_single_line','operation_line_width','operation_bold','operation_ascending','summary_after')},'role':access_role(bot,uid,cid),'appearance':view_settings(bot,uid,cid),'telegram_currency':panel.get('currency') or 'ARS','mode':'mini','finance_mode':(bot.effective_finance_mode(cid) if hasattr(bot,'effective_finance_mode') else bot.chat_rules(cid).finance_mode(cid) if hasattr(bot,'chat_rules') and bot.chat_rules(cid) else 'visible'),'owner':is_owner(bot,uid),'private':cid==uid,'user_id':str(uid)}
    if action=='finance_mode':
        mode=p.get('mode')
        if mode not in ('visible','compact','silent','off'):raise ValueError('Неверный режим финансов.')
        rules=bot.chat_rules(scope_id(bot,cid))
        if rules is None:raise PermissionError('Нет доступа.')
        rules.set_setting(scope_id(bot,cid),'finance_mode',mode);bot.system_routes().mode_cache.pop(scope_id(bot,cid),None);bot.MEGA.mark_dirty()
        return {'notice':'Режим финансов сохранён.'}
    if action=='timer':
        if p.get('key') in ('ack','render'):raise ValueError('Таймер старого Telegram-интерфейса больше не используется.')
        s.set_timer(cid,p['key'],p['seconds']);bot.MEGA.mark_dirty();return {'notice':'Таймер сохранён.'}
    if action=='preference':
        if type(p.get('enabled')) is not bool:raise ValueError('Некорректная настройка')
        s.set_operation_display(cid,p['key'],int(p['enabled']));bot.MEGA.mark_dirty();return {'notice':'Настройка сохранена.'}
    if action=='display_setting':
        raise ValueError('Оформление настраивается в Mini App, а не в Telegram.')
    if action in ('interface','mode'):
        raise ValueError('Доступен только Mini App.')
    currency=s.validate_currency(p.get('currency','ARS'))
    if currency not in (s.currencies(cid) or ['ARS']):raise ValueError('Выберите существующую валюту')
    day=_day(p.get('day') or bot.today());page=_integer(p.get('page',0),0,10000)
    if action=='currency_add':
        new=s.validate_currency(p.get('new_currency',''));s.ensure_currency(cid,new);bot.MEGA.mark_dirty();return {'notice':'Валюта добавлена.'}
    if action=='currency_remove':
        if not s.remove_unused_currency(cid,currency):raise ValueError('Валюта используется или не может быть удалена.')
        bot.MEGA.mark_dirty();return {'notice':'Валюта удалена.'}
    if action=='currency_mode':
        s.set_currency_view_mode(cid,currency,p.get('mode'));bot.MEGA.mark_dirty();return {'notice':'Режим валюты сохранён.'}
    if action=='month':
        result=s.month_summary(cid,day[:7],currency);reserve=s.reserve_summary(cid,currency,result['closing']);return {'reserve':{k:(v if k=='enabled' else str(v)) for k,v in reserve.items()},'summary':{k:str(result[k]) for k in ('opening','closing','income','expense')},'articles':[{**r,'expense_minor':str(r['expense_minor'])} for r in result['articles']],'series':[{'day':r['day'],'balance':str(r['balance'])} for r in result.get('series',[])]}
    if action=='articles':
        cat=p.get('category');cat=None if cat is None else _integer(cat,0,2**31-1)
        r=s.article_report(cid,_day(p.get('start') or day),_day(p.get('end') or day),currency,category_id=cat,page=page,limit=30)
        return {'total':str(r['total']),'articles':[{**x,'expense_minor':str(x['expense_minor'])} for x in r['articles']], 'entries':[{**x,'amount_minor':str(x['amount_minor'])} for x in r['entries']], 'more':r['more'], 'categories':s.categories(cid,currency)}
    if action=='reserve':
        r=s.reserve(cid,currency);return {**r,**{k:str(r[k]) for k in ('target','effective','available','balance')},'entries':[{**x,'amount_minor':str(x['amount_minor'])} for x in r['entries']]}
    rules=bot.chat_rules(cid)
    if not rules or (bot.effective_finance_mode(cid,rules) if hasattr(bot,'effective_finance_mode') else rules.finance_mode(cid))=='off':raise PermissionError('Финансы этого чата выключены.')
    if action=='parse_text':
        editing='uid' in p
        if editing:_record(s,cid,currency,p)
        tx=_text_transaction(bot,p,currency,editing)
        return {'amount':str(tx.amount_minor),'currency':tx.currency,'note':tx.note,'ambiguous':tx.ambiguous}
    if action=='telegram_edit':
        rec=_record(s,cid,currency,p)
        return bot.mini_send_edit(cid,uid,rec)
    if action=='create':
        key=p.get('request_id')
        if not isinstance(key,str) or not re.fullmatch('[0-9a-f]{32}',key):raise ValueError('Некорректный ID запроса')
        tx=_text_transaction(bot,p,currency) if 'text' in p else _tx(p,currency)
        if tx.ambiguous and (p.get('confirmed_amount')!=str(tx.amount_minor) or p.get('confirmed_currency')!=tx.currency):
            raise ValueError('Неоднозначная сумма. Разберите текст и подтвердите найденную сумму и валюту.')
        routes=(bot.unified_routes(cid) if hasattr(bot,'unified_routes') else bot.system_routes().routes_fast(cid)) if bot.OWNER_ID else []
        if s.source_event_rows(cid,'web:'+str(uid)+':'+key):return {'notice':'Операция уже принята.'}
        if routes or (hasattr(rules,'get_setting') and rules.get_setting(cid,'web_create:'+str(uid)+':'+key,'')):return routed_create(bot,rules,uid,cid,key,day,tx,routes)
        inserted,_=s.add_transaction(cid,'web:'+str(uid)+':'+key,day,tx,0)
        if inserted:bot.MEGA.mark_dirty(s.finance_id(cid),'finance')
        return {'notice':'Операция сохранена.' if inserted else 'Операция уже принята.'}
    if action=='edit':
        rec=_record(s,cid,currency,p);tx=_text_transaction(bot,p,currency,True) if 'text' in p else _tx(p,currency)
        if not bot._finance_change(cid,rec,tx,new_day=day,expected_revision=rec['revision']):raise ValueError('Запись не изменена')
        return {'notice':'Операция изменена.'}
    if action in ('delete_preview','delete'):
        entries=p.get('entries')
        if not isinstance(entries,list) or not 1<=len(entries)<=40:raise ValueError('Выберите от 1 до 40 записей')
        rows=[_record(s,cid,currency,x) for x in entries if isinstance(x,dict)]
        if len(rows)!=len(entries) or len({r['uid'] for r in rows})!=len(rows):raise ValueError('Некорректный выбор')
        if action=='delete_preview':
            ttl=s.timers(cid)['single_confirm' if len(rows)==1 else 'bulk_confirm']
            # A disabled UI timer still leaves a short-lived signed security challenge.
            expires=int(time.time())+(ttl or 600)
            return {'expires':expires,'ticket':_ticket(bot,uid,cid,currency,rows,expires),'sum':str(sum(r['amount_minor'] for r in rows)),'count':len(rows)}
        expires=_integer(p.get('expires'),1,2**53-1);ticket=p.get('ticket')
        if expires<int(time.time()) or not isinstance(ticket,str) or not hmac.compare_digest(ticket,_ticket(bot,uid,cid,currency,rows,expires)):raise ValueError('Подтверждение истекло. Выберите заново.')
        expected={r['id']:(r['uid'],r['amount_minor'],r['currency'],r['revision']) for r in rows}
        removed=s.bulk_delete(cid,list(expected),expected);bot.MEGA.mark_dirty();bot._sync_bulk_finance(cid,removed)
        return {'notice':'Удалено операций: '+str(len(removed))}
    if action=='assign':
        rec=_record(s,cid,currency,p);category=_integer(p.get('category'),0,2**31-1)
        s.assign_category(cid,rec['uid'],currency,category or None,expected_revision=rec['revision']);bot.MEGA.mark_dirty()
    elif action=='category_save':
        cat=p.get('category');cat=None if cat is None else _integer(cat,1,2**31-1)
        name=p.get('name');words=p.get('keywords','')
        if not isinstance(name,str) or not isinstance(words,str) or len(words)>2000:raise ValueError('Неверные данные статьи')
        s.save_category_details(cid,currency,name,words,cat);bot.MEGA.mark_dirty()
    elif action=='category_delete':
        if not s.delete_category(cid,_integer(p.get('category'),1,2**31-1),currency):raise ValueError('Статья не найдена.')
        bot.MEGA.mark_dirty();return {'notice':'Статья удалена. Операции сохранены.'}
    elif action=='category_detail':
        cat=s.category(cid,_integer(p.get('category'),0,2**31-1),currency)
        if not cat:raise ValueError('Статья не найдена')
        return cat
    elif action=='reserve_enabled':
        if type(p.get('enabled')) is not bool:raise ValueError('Некорректный режим')
        s.set_reserve_enabled(cid,currency,p['enabled']);bot.MEGA.mark_dirty()
    elif action=='reserve_save':
        tx=_tx(p,currency);recid=p.get('id')
        if tx.amount_minor<=0:raise ValueError('Нужна положительная сумма')
        if recid is None:s.reserve_add(cid,currency,tx.note or 'Без имени',tx.amount_minor)
        elif not s.reserve_change(cid,currency,_integer(recid,1,2**31-1),tx.note,tx.amount_minor):raise ValueError('Резерв не найден')
        bot.MEGA.mark_dirty()
    elif action=='reserve_delete':
        if not s.reserve_remove(cid,currency,_integer(p.get('id'),1,2**31-1)):raise ValueError('Резерв не найден')
        bot.MEGA.mark_dirty()
    else:raise ValueError('Неизвестное действие')
    return {'notice':'Сохранено.'}

_ASSETS=Path(__file__).with_name('mini_assets')
HTML=(_ASSETS/'index.html').read_text(encoding='utf-8').replace('{{MINI_CSS}}',(_ASSETS/'style.css').read_text(encoding='utf-8'))
JS=(Path(__file__).with_name('mini_assets')/'app.js').read_text(encoding='utf-8')


async def dispatch(bot,request,heavy=None):
    from aiohttp import web
    import asyncio
    headers={'Cache-Control':'no-store','X-Content-Type-Options':'nosniff','Referrer-Policy':'no-referrer',
             'Content-Security-Policy':"default-src 'none'; script-src 'self' https://telegram.org; style-src 'unsafe-inline'; connect-src 'self'; img-src 'self' data:; base-uri 'none'; form-action 'none'; frame-ancestors 'self' https://web.telegram.org https://*.telegram.org"}
    if not url(bot):return web.Response(status=404,headers=headers)
    if request.path=='/mini' and request.method=='GET':return web.Response(text=HTML,content_type='text/html',headers=headers)
    if request.path=='/mini/app.js' and request.method=='GET':return web.Response(text=JS,content_type='application/javascript',headers=headers)
    if request.path not in ('/mini/api','/mini/upload') or request.method!='POST':return web.Response(status=405,headers=headers)
    try:
        if not bot.BOOT_READY.is_set():return web.json_response({'error':'Бот восстанавливает базу. Повторите позже.'},status=503,headers=headers)
        auth=request.headers.get('Authorization','')
        if not auth.startswith('tma '):raise PermissionError('Откройте приложение из Telegram.')
        uid,verified_start=authenticate(auth[4:],bot.BOT_TOKEN,with_start=True)
        origin=request.headers.get('Origin')
        if origin and origin!=url(bot).removesuffix('/mini'):raise PermissionError('Неверный источник запроса.')
        if request.path=='/mini/upload':
            import shutil, uuid
            cid=int(request.headers.get('X-Chat-Id','0'))
            if not restore_access(bot,uid,cid):raise PermissionError('Нет прав восстановления.')
            if restore_scope_busy(bot,cid):raise RuntimeError('Восстановление уже выполняется')
            from urllib.parse import unquote
            import restore
            filename=unquote(request.headers.get('X-File-Name','archive.zip'))
            restore_mode=request.headers.get('X-Restore-Mode','all')
            if restore_mode not in ('all','selected','full_preview'):raise ValueError('Неверная область восстановления.')
            legacy=not filename.lower().endswith('.zip')
            if restore_mode in ('selected','full_preview') and legacy:raise ValueError('Для директивной замены нужен бизнес-ZIP.')
            if restore_mode in ('selected','full_preview') and not directive_owner(bot,uid,cid):raise PermissionError('Директивная замена доступна владельцу системы.')
            if legacy:restore.file_format(filename)
            limit=restore.MAX_ARCHIVE_BYTES if legacy else 40*1024*1024
            if request.content_type not in ('application/zip','application/octet-stream') or request.content_length is None or not 0<request.content_length<=limit:raise ValueError('Недопустимый размер или тип архива.')
            root=_restore_root(bot);token=uuid.uuid4().hex
            with bot.RESTORE_MUTEX:
                upload_key=_check_upload_idle(bot,root,uid,cid)
                _clear_restore_checks(root,uid,cid)
                stage=root/f'{uid}_{cid}_{token}';stage.mkdir(mode=0o700)
                _UPLOAD_CHECKS.add(upload_key)
            source=stage/'upload.zip';size=0
            try:
                with source.open('xb') as f:
                    async for block in request.content.iter_chunked(256*1024):
                        size+=len(block)
                        if size>limit:raise ValueError('Архив слишком большой.')
                        f.write(block)
                if size!=request.content_length:raise ValueError('Неполный архив.')
                fn=legacy_restore_preview if legacy else restore_preview
                args=(bot,uid,cid,token,source,filename) if legacy else (bot,uid,cid,token,source)
                result=await (heavy.run(fn,*args) if heavy else asyncio.to_thread(fn,*args))
                # One-shot expiry; no polling or per-user threads.
                transport=getattr(bot.TG,'transport',None)
                if transport and not result.get('restored'):transport.later(max(0,result['expires']-time.time()),lambda:shutil.rmtree(stage,ignore_errors=True))
                return web.json_response(result,headers=headers)
            except BaseException:
                shutil.rmtree(stage,ignore_errors=True);raise
            finally:
                with bot.RESTORE_MUTEX:_UPLOAD_CHECKS.discard(upload_key)
        if request.content_type!='application/json' or request.content_length is None or not 0<request.content_length<=16384:raise ValueError('Некорректный запрос')
        payload=await request.json()
        slow=isinstance(payload,dict) and payload.get('action') in ('chat_audit','chat_reconcile','role_list','role_pick_begin','group_attach','export','restore_apply','restore_prepare','restore_direct','restore_direct_selected','legacy_restore_apply','google_report','google_check','google_period','google_repair')
        result=await (heavy.run(data,bot,uid,payload,verified_start) if heavy and slow else asyncio.to_thread(data,bot,uid,payload,verified_start))
        return web.json_response(result,headers=headers)
    except Exception as exc:
        context=getattr(exc,'restore_context',None)
        if context:
            labels={'verify_archive':'Проверка ZIP','prepare_reminders':'Подготовка напоминаний','reminder_preflight':'Проверка сервера напоминаний','verify_routes':'Проверка получателей пересылки','prepare_local':'Проверка схемы SQLite','backup_destination':'Резервная копия назначения','replace_local':'Замена строк SQLite','commit_local':'Запись модулей','after_commit':'Действия после записи'}
            phase=labels.get(context['phase'],context['phase'])
            if context['module']:phase+=' / '+context['module']
            reason=str(exc)[:180] if isinstance(exc,(ValueError,RuntimeError,PermissionError)) else type(exc).__name__
            if not isinstance(exc,(ValueError,RuntimeError,PermissionError)):bot.LOG.exception('Mini App restore failed')
            state='Подтверждено модулей: '+str(context['committed'])+'. Проверьте данные перед повтором.' if context['commit_started'] else 'Бизнес-модули назначения не заменены.'
            retry=' ZIP сохранён до истечения проверки.' if context['retry_archive'] else ''
            error=f"{context['source']} → {context['target']}. {phase}: {reason}. {state}{retry}"
            return web.json_response({'error':error,'restore':context},status=400 if isinstance(exc,(ValueError,PermissionError)) else 503,headers=headers)
        if isinstance(exc,PermissionError):return web.json_response({'error':str(exc)},status=403,headers=headers)
        if isinstance(exc,(ValueError,TypeError,KeyError,OverflowError)):return web.json_response({'error':str(exc)[:180] if isinstance(exc,ValueError) else 'Некорректный запрос или параметры.'},status=400,headers=headers)
        if isinstance(exc,RuntimeError):return web.json_response({'error':'База временно недоступна. Повторите позже.'},status=503,headers=headers)
        bot.LOG.exception('Mini App request failed')
        return web.json_response({'error':'Запрос не подтверждён. Проверьте данные перед повтором.'},status=503,headers=headers)
