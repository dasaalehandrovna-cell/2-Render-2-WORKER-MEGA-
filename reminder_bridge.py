"""Direct authenticated dispatcher adapter for SPLIT7 reminders.
No Telegram token or duplicate reminder database in the remote-facing API.
No task queue; a reminder request never runs inside a finance SQL transaction.
"""
import hmac
import copy
import logging
import time
import hashlib
import json
import os
import threading
import urllib.request

URL=os.getenv('REMINDER_URL','').rstrip('/')
KEY=os.getenv('REMINDER_KEY','')
METHODS={'send_message':'sendMessage','edit_message_text':'editMessageText','delete_message':'deleteMessage'}
HOME='🧭 Режимы'
FINANCE='💼 Финансы'
FORWARD='🔁 Пересылка'
REMINDERS='⏰ Напоминалка'
BUTTONS={HOME,FINANCE,REMINDERS}
COMMANDS={'/remind','/reminders','/напоминалки','/rembackup'}

def configured():
    return bool(URL.startswith(('https://','http://')) and KEY)

def request(update):
    if not configured():raise RuntimeError('Reminder server not configured')
    body=json.dumps(update,ensure_ascii=False).encode()
    req=urllib.request.Request(URL+'/v1/update',data=body,headers={'Content-Type':'application/json','Authorization':'Bearer '+KEY,'X-Reminder-Effects':'1'},method='POST')
    with urllib.request.urlopen(req,timeout=__import__('fast_engine').request_timeout('reminder_request',default=8)) as response:
        result=json.load(response)
    if not result.get('ok') or not isinstance(result.get('effects',[]),list):raise RuntimeError('Reminder server response invalid')
    return result

def relay(bot,cid,update):
    try:
        # Each webhook already runs in its own HTTP thread. Await the business
        # response, not a reverse HTTP callback for the interactive Telegram UI.
        callback_data=(update.get('callback_query') or {}).get('data','')
        generation=bot.PANEL_UI.begin(bot.STORE,cid) if not callback_data.startswith('rd:') and bot.STORE.panel(cid).get('view_screen')=='reminder' else None
        # Shared business identity is only for the delegated menu/list. A
        # delivery receipt rd: remains bound to the real Telegram target.
        scope=bot.STORE.finance_id(cid) if hasattr(bot.STORE,'finance_id') and not callback_data.startswith('rd:') else cid
        wire=update;real_mid=None;wire_mid=None
        if scope!=cid:
            wire=copy.deepcopy(update)
            if 'message' in wire:
                message=wire['message'];real_mid=int(message['message_id'])
                # Deterministic disjoint namespace: remote create() hashes the
                # message id for idempotency. Never use it with Telegram API.
                wire_mid=-int.from_bytes(hashlib.sha256(f'{cid}:{real_mid}'.encode()).digest()[:7],'big')-1
                message['message_id']=wire_mid;message['chat']['id']=scope
                wire['update_id']=wire_mid
            else:wire['callback_query']['message']['chat']['id']=scope
        result=request(wire)
        if scope!=cid and hasattr(bot,'business_id') and bot.business_id(cid)!=scope:
            return False  # Do not expose returned private data after revocation.
        effects=result.get('effects',[])
        if callback_data.startswith('rd:') and not effects:
            # The dispatcher may reject a stale/unverified receipt. Never claim
            # completion; users can finish explicitly from the current list.
            bot.safe_call('sendMessage',{'chat_id':cid,'text':'⏰ Выполнение этой кнопкой не подтверждено. Откройте актуальную напоминалку и нажмите «Выполнить».'})
            return False
        if any((item.get('params') or {}).get('chat_id')!=scope for item in effects):raise ValueError('Unexpected reminder response scope')
        for item in effects:
            if scope!=cid:
                item=copy.deepcopy(item);params=item['params'];params['chat_id']=cid
                for key in ('message_id','reply_to_message_id'):
                    if wire_mid is not None and params.get(key)==wire_mid:params[key]=real_mid
            try:effect(bot,item,interactive=True,generation=generation)
            except Exception:
                if callback_data.startswith('rd:') and item.get('method')=='edit_message_text':
                    text=(item.get('params') or {}).get('text','')
                    if isinstance(text,str) and text:
                        bot.LOG.warning('REMINDER result edit failed chat=%s; sending acknowledgement',cid)
                        bot.safe_call('sendMessage',{'chat_id':cid,'text':text})
                        continue
                raise
        return True
    except Exception as exc:
        bot.LOG.warning('Reminder direct request failed chat=%s type=%s',cid,type(exc).__name__)
        sent=bot.safe_call('sendMessage',{'chat_id':cid,'text':('⏰ Не удалось подтвердить выполнение через сервер. Проверьте список напоминаний и попробуйте ещё раз.' if (update.get('callback_query') or {}).get('data','').startswith('rd:') else '⏰ Напоминалка недоступна или ответ не подтверждён. Финансы не изменены. Проверьте список перед повтором.')})
        if isinstance(sent,dict) and sent.get('message_id'):
            timer=threading.Timer(5,bot.safe_call,args=('deleteMessage',{'chat_id':cid,'message_id':sent['message_id']}))
            timer.daemon=True;timer.start()
        return False

def target_scope(bot,cid,user):
    if not bot.can_manage(cid,user,'group' if cid<0 else 'private'):return []
    try:
        accounts=bot.system_owner_ids() if bot.system_owner(user) else {int(user)}
        result={}
        for account in accounts:
            for x in bot.tenant_rules(account).known_chats():
                dest=int(x['chat_id'])
                if x.get('chat_type')=='inactive':continue
                if (dest>0 and dest in accounts) or (dest<0 and dest not in bot.system_routes()._disabled() and bot.can_manage(dest,user,'group')):
                    result[dest]={'id':dest,'title':str(x.get('title') or '')[:100]}
        # Use the same group candidates as the Mini App, with the existing
        # manager-only reminder permission; never expose another tenant's chat.
        from mini_app import group_catalog_candidates
        for x in group_catalog_candidates(bot,user):
            dest=int(x['chat_id'])
            if x['chat_type'] not in ('channel','inactive') and bot.can_manage(dest,user,'group') and dest not in bot.system_routes()._disabled():
                result[dest]={'id':dest,'title':str(x.get('title') or dest)[:100]}
        return list(result.values())
    except Exception:return []


def message(bot,msg,open_menu=False):
    raw=dict(msg)
    if open_menu:raw['text']='/reminders';raw.pop('entities',None)
    return relay(bot,msg['chat']['id'],{'update_id':int(msg['message_id']),'message':raw,'reminder_targets':target_scope(bot,msg['chat']['id'],msg['from']['id'])})

def callback(bot,cb):
    return relay(bot,cb['message']['chat']['id'],{'update_id':int(cb['message']['message_id']),'callback_query':cb,'reminder_targets':target_scope(bot,cb['message']['chat']['id'],cb['from']['id']) if cb['data'].startswith('rem:') else []})

def button_key(label):return hashlib.sha256(label.encode()).hexdigest()[:24]

# Exact navigation captions, not broad emoji/prefix matches (which would
# misclassify amounts, date selectors and switches).
NAVIGATION={HOME,FINANCE,FORWARD,REMINDERS,'🏠 Сегодня','📊 Месяц',
    '📚 Расходы по статьям','🧳 Гомонок','🧮 После каждой операции',
    '✏️ Операции','⚙️ Финансы валюты','💱 Валюты','ℹ️ Помощь',
    '⚙️ Настройки','⬅️ Настройки','🎛 Интерфейс','⬅️ К дню',
    '⬅️ К пересылке','📋 Пары чатов','💰 Финансы чатов','👀 Обнаруженные чаты',
    '📊 Google Excel','⬅️ Google Excel','⚙️ Режимы Google','📊 Режим 1','📈 Режим 2'}
REMINDER_NAV={'rem:list':'⏰ Напоминалки','rem:add':'⏰ ➕ Добавить',
              'rem:list:0:1':'⏰ Завершённые'}

DIRECT_LABELS={'prev':'◀️ День','next':'День ▶️','today':'🏠 Сегодня','calendar':'📅 Календарь',
    'month':'📊 Месяц','operations':'✏️ Операции','running':'🧮 После каждой операции',
    'reserve':'🧳 Гомонок','help':'ℹ️ Помощь','settings':'⚙️ Настройки','currencies':'💱 Валюты',
    'articles':'📚 Расходы по статьям','backday':'⬅️ К дню'}
DIRECT_CODES={label:code for code,label in DIRECT_LABELS.items()}

def inline_button(label,actions,direct=None):
    if direct and label in direct:return {'text':label,'callback_data':direct[label]}
    code=DIRECT_CODES.get(label)
    if code:return {'text':label,'callback_data':'n:'+code}
    # Telegram permits 64 UTF-8 bytes; retain the stable mapping only for
    # long captions or generic controls with no explicit command prefix.
    if len(('c:'+label).encode('utf-8'))<=64 and (not label.isascii() or label.isdecimal()):
        return {'text':label,'callback_data':'c:'+label}
    key=button_key(label);actions[key]='nav:'+label
    return {'text':label,'callback_data':'u:'+key}

def layout(markup,mode,remote=False,inline_days=False):
    """One button, one placement. Both keyboards use existing handlers."""
    if not markup:return None,None,{}
    actions={};rows=[];inline=[];seen=set();direct=markup.get('direct_actions',{})
    if mode=='inline' and not remote:
        for row in markup.get('keyboard',[]):
            direct_row=[inline_button(b['text'],actions,direct) for b in row if b.get('text') and set(b)=={'text'}]
            if direct_row:inline.append(direct_row)
        return None,{'inline_keyboard':inline} if inline else None,actions
    if remote:
        if mode=='hybrid':
            rows=[[{'text':label} for label in REMINDER_NAV.values()]]
            actions.update({button_key(label):action for action,label in REMINDER_NAV.items()})
        for row in markup.get('inline_keyboard',[]):
            lower=[];upper=[]
            for b in row:
                label=b.get('text','');action=b.get('callback_data','')
                if not label or not (action.startswith('rem:') or action=='dsp:home'):continue
                if mode=='hybrid' and (action in REMINDER_NAV or action in ('rem:list:0:0','dsp:home')):continue
                upper.append(dict(b))
                if action=='rem:noop' or mode!='lower':continue
                base='⏰ '+label;name=base;n=1
                while button_key(name) in actions and actions[button_key(name)]!=action:n+=1;name=f'{base} · {n}'
                if button_key(name) in actions:continue
                actions[button_key(name)]=action;lower.append({'text':name})
            if lower:rows.append(lower)
            if upper:inline.append(upper)
        source=[[{'text':FINANCE},{'text':HOME},{'text':'🎛 Интерфейс'},{'text':'⚙️ Настройки'}]]
    else:source=markup.get('keyboard',[])
    for row in source:
        lower=[];upper=[]
        for b in row:
            label=b.get('text','')
            if not label or (mode=='hybrid' and label in seen and label!='·'):continue
            seen.add(label)
            if set(b)-{'text'}:
                if mode!='inline':lower.append(b)
                continue
            if mode=='lower' or (mode=='hybrid' and label in NAVIGATION):lower.append(b)
            else:upper.append(inline_button(label,actions,direct))
        if lower:rows.append(lower)
        if upper:inline.append(upper)
    if mode=='lower' and inline_days and not remote:
        labels=('◀️ День','🏠 Сегодня','День ▶️')
        rows=[[b for b in row if b.get('text') not in labels] for row in rows]
        rows=[row for row in rows if row]
        inline.append([inline_button(label,actions,direct) for label in labels])
    dock={**({k:v for k,v in markup.items() if k!='direct_actions'} if not remote else {}),'keyboard':rows,'resize_keyboard':True} if mode!='inline' and rows else None
    upper={'inline_keyboard':inline} if inline and (mode!='lower' or inline_days) else None
    return dock,upper,actions if remote or mode!='lower' or inline_days else {}

def effect(bot,payload,*,interactive=False,generation=None):
    """Only the trusted reminder service may use these three Telegram methods."""
    name=payload.get('method');method=METHODS.get(name)
    params=payload.get('params')
    if not method or not isinstance(params,dict) or payload.get('files'):raise ValueError('Unsupported reminder effect')
    allowed={'chat_id','text','message_id','reply_markup','reply_to_message_id'}
    if set(params)-allowed or type(params.get('chat_id')) is not int or not params['chat_id']:raise ValueError('Invalid reminder parameters')
    if params['chat_id']<0 and params['chat_id'] in bot.system_routes()._disabled():raise ValueError('Archived chat')
    if name in ('edit_message_text','delete_message') and (type(params.get('message_id')) is not int or params['message_id']<=0):raise ValueError('Invalid message id')
    if name!='delete_message' and (not isinstance(params.get('text'),str) or not params['text'].strip() or len(params['text'])>4096):raise ValueError('Invalid text')
    if params.get('reply_markup') is None:params={k:v for k,v in params.items() if k!='reply_markup'}
    elif set(params['reply_markup'])!={'inline_keyboard'}:raise ValueError('Only reminder inline buttons allowed')
    # Menu cards share LOWER's panel; delivery notifications (rd:) stay separate.
    markup=params.get('reply_markup') or {}
    menu=any(str(b.get('callback_data','')).startswith('rem:') or b.get('callback_data')=='dsp:home' for row in markup.get('inline_keyboard',[]) for b in row)
    if menu and name in ('send_message','edit_message_text'):
        cid=params['chat_id']
        if interactive and (bot.STORE.panel(cid).get('view_screen')!='reminder' or (generation is not None and not bot.PANEL_UI.current(bot.STORE,cid,generation))):return True # newer navigation owns the window
        # Mini App intentionally suppresses legacy finance panels. Explicit
        # Telegram reminder menus still use their own inline message; sending
        # via panel_write() here was a no-op and falsely reported failure.
    # Explicitly treat Telegram's unchanged edit as successful.
    try:return bot.TG.call(method,params,timeout=5)
    except bot.TelegramError as exc:
        if method=='editMessageText' and exc.code==400 and 'message is not modified' in str(exc).lower():return True
        if method=='deleteMessage' and exc.code==400 and 'message to delete not found' in str(exc).lower():return True
        raise

def serve(handler,bot):
    def answer(status,obj):
        data=json.dumps(obj,ensure_ascii=False).encode();handler.send_response(status);handler.send_header('Content-Type','application/json');handler.send_header('Content-Length',str(len(data)));handler.end_headers();handler.wfile.write(data)
    if not KEY or not hmac.compare_digest(handler.headers.get('Authorization',''),'Bearer '+KEY) or handler.headers.get('X-Module')!='reminders':
        return answer(403,{'ok':False})
    try:
        n=int(handler.headers.get('Content-Length','0'))
        if not 0<n<=200000:return answer(413,{'ok':False})
        data=json.loads(handler.rfile.read(n));result=effect(bot,data)
        return answer(200,{'ok':True,'result':result})
    except (ValueError,TypeError,KeyError,AttributeError):return answer(400,{'ok':False})
    except Exception as exc:
        bot.LOG.warning('Reminder Telegram effect failed: %s',type(exc).__name__)
        return answer(502,{'ok':False})


def serve_backup(handler,bot):
    from reminder_backup import operate,error_code
    def answer(status,obj):
        data=json.dumps(obj,ensure_ascii=False).encode()
        try:
            handler.send_response(status);handler.send_header('Content-Type','application/json');handler.send_header('Content-Length',str(len(data)));handler.end_headers();handler.wfile.write(data)
        except (BrokenPipeError,ConnectionResetError):pass # cloud result remains durable; client retries by content hash
    if not KEY or not hmac.compare_digest(handler.headers.get('Authorization',''),'Bearer '+KEY) or handler.headers.get('X-Module')!='reminders':
        return answer(403,{'ok':False})
    if not bot.BOOT_READY.is_set():return answer(503,{'ok':False,'error':'MEGA_BOOT_PENDING'})
    if not bot.MEGA.enabled or bot.MEGA._rclone_env is None:
        reason=bot.MEGA.setup_problem or 'MEGA_NOT_READY'
        return answer(503,{'ok':False,'error':reason})
    body={}
    try:
        n=int(handler.headers.get('Content-Length','0'))
        if not 0<n<=17*1024*1024:return answer(413,{'ok':False})
        body=json.loads(handler.rfile.read(n))
        result=operate(bot.MEGA,int(bot.OWNER_ID),body)
        return answer(200,{'ok':True,**result})
    except (ValueError,TypeError,KeyError,AttributeError) as exc:
        code=error_code(exc);action=body.get('action') if isinstance(body,dict) else None
        action=action if action in ('list','restore','events','snapshot') else 'unknown'
        bot.LOG.warning('Reminder MEGA rejected action=%s reason=%s',action,code)
        return answer(400,{'ok':False,'error':code})
    except Exception as exc:
        bot.LOG.warning('Reminder MEGA request failed: %s',type(exc).__name__)
        return answer(503,{'ok':False})


KEEPALIVE_SECONDS=540

def ping_once():
    with urllib.request.urlopen(URL+'/healthz',timeout=__import__('fast_engine').request_timeout('peer_check',default=5)) as response:
        data=json.load(response)
        return {'http':response.status,'ready':data.get('ready'),'mega':data.get('mega_ready'),'scheduler':data.get('scheduler_ready'),'version':data.get('version')}

def keepalive_loop():
    log=logging.getLogger(__name__);last=None
    while True:
        try:status=ping_once()
        except Exception as exc:status=type(exc).__name__
        if status!=last:
            log.info('Reminder peer health=%s interval=%ss',status,KEEPALIVE_SECONDS);last=status
        time.sleep(KEEPALIVE_SECONDS)
