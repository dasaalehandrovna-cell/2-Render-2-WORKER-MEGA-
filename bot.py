#!/usr/bin/env python3
"""Mini_app 2.7.114 — independent Mini App edition."""
import asyncio
import csv
import hashlib
import tempfile
import gzip
import io
import http.client
import json
from html import escape
import logging
import os
import re
import sqlite3
from contextlib import closing
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from zoneinfo import ZoneInfo

from finance_parser import parse_transaction, Transaction
from finance_business import parse_financial_message, explicit_currency, finance_input_issue
from storage import Storage,SQL_TRACE,BUSINESS_SCOPE
from panel_ui import PanelUI,append_phrase
import fast_engine
import mini_group
import mini_app

PANEL_UI=PanelUI()
from forwarding_sql import ForwardStore, ForwardEngine
import forwarding_handlers
import restore
import ui
import render_memory
import business_export
import reminder_bridge as reminders
import google_menu
import google_auto
import google_technical
import google_sheets
from mega_backup import MegaSnapshots, MegaUploadError
from mega_restore_v275 import restore_from_mega
from peer_keepalive import PeerKeepalive, clean_url
from tenant_auth import TenantDirectory


def load_env():
    path=Path('.env')
    if path.exists():
        for line in path.read_text('utf-8').splitlines():
            if line.strip() and not line.lstrip().startswith('#') and '=' in line:
                k,v=line.split('=',1)
                os.environ.setdefault(k.strip(),v.strip().strip('"').strip("'"))

load_env()
def env_first(*keys):
    """Read Render variables, supporting aliases from the older Mini deployment."""
    for key in keys:
        value = os.getenv(key, '').strip()
        if value:
            return value
    return ''


BOT_TOKEN=env_first('BOT_TOKEN','TELEGRAM_BOT_TOKEN','B_T')
OWNER_ID=int(env_first('OWNER_ID','ID') or 0)
# WEBHOOK_URL_FORCE=1 is honored; otherwise PUBLIC_URL has priority.
URL_KEYS=('WEBHOOK_URL','PUBLIC_URL','APP_URL') if os.getenv('WEBHOOK_URL_FORCE')=='1' else ('PUBLIC_URL','WEBHOOK_URL','APP_URL')
PUBLIC_URL=env_first(*URL_KEYS).rstrip('/')
# URLs with an existing /webhook suffix are normalized, preventing /webhook/webhook.
if PUBLIC_URL.endswith('/webhook'):
    PUBLIC_URL=PUBLIC_URL[:-len('/webhook')]
WEBHOOK_SECRET=env_first('WEBHOOK_SECRET')
DATA_DIR=env_first('MINI_APP_DATA_DIR') or str(Path(env_first('DATA_DIR','MINI_OTHER_DB_DIR') or 'data')/'mini_app')
PORT=int(env_first('PORT') or '10000')
TZ=ZoneInfo(os.getenv('TZ','America/Argentina/Buenos_Aires'))
# 0 is not a Telegram chat. Render deployments often have BACKUP_CHAT_ID=0
# as an old placeholder; never treat it as an enabled remote backup.
_BACKUP_CHAT_RAW=os.getenv('BACKUP_CHAT_ID','').strip()
BACKUP_CHAT_ID=('' if _BACKUP_CHAT_RAW.lstrip('+-').isdigit()
                and int(_BACKUP_CHAT_RAW)==0 else _BACKUP_CHAT_RAW)
DELETE_INPUT_MESSAGES=os.getenv('DELETE_INPUT_MESSAGES','1').lower() in {'1','true','yes'}
REQUIRE_BACKUP_FOR_DELETE=os.getenv('REQUIRE_BACKUP_FOR_DELETE','1').lower() in {'1','true','yes'}
# Telegram removes the keyboard when its carrier is deleted. Always keep it.
KEEP_KEYBOARD_MESSAGE=True
FINANCE_PANEL_QUIET_SECONDS=3.0
LOG=logging.getLogger('finance23')
logging.basicConfig(level=os.getenv('LOG_LEVEL','INFO').upper(),format='%(asctime)s %(levelname)s %(message)s')
if _BACKUP_CHAT_RAW and not BACKUP_CHAT_ID:
    LOG.warning('BACKUP_CHAT_ID=0 is invalid; auxiliary Telegram backup disabled')
STORE=Storage(DATA_DIR)
import mini_recovery
MEGA=mini_recovery.new_mega(DATA_DIR)
STORE.on_critical_commit=lambda cid,module:MEGA.mark_dirty(cid,module)
BOOT_READY=threading.Event()
WEBHOOK_REGISTERED=threading.Event()
BOOT_RECOVERY_STATUS={"state":"starting","attempt":0,"reason":"","retry_seconds":0}
FWD=ForwardStore(DATA_DIR,OWNER_ID)
PEER=PeerKeepalive(FWD,OWNER_ID)
# Engine initialized after Telegram client is constructed. No global DB/buttons lock.
FWD_ENGINE=None
ALLOW_GROUP_FINANCE=os.getenv('ALLOW_GROUP_FINANCE','0').lower() in {'1','true','yes'}
# Mini App always uses the ordinary bot's free-form financial parser.
# Old Render environments set FINANCE_LEGACY_INPUT=0; ignore that legacy switch.
FINANCE_LEGACY_INPUT=True
# Edition is fixed at build time; there is NO Render or menu switch.
BUILD_NAME='mini_app_only'
# Transient restore job metadata. The only lock below protects *restore actions*,
# never normal Telegram finance/UI handlers. No global button/database lock.
RESTORE_MUTEX=threading.Lock()
RESTORE_BUSY=set()
RESTORE_ACTIVE_JOBS={}
RESTORE_PENDING={}
RESTORE_STATUS={}
RESTORE_CONFIRM_SECONDS=20*60

class TelegramError(RuntimeError):
    def __init__(self,message,code=0):
        super().__init__(message)
        self.code=code

class Telegram:
    def __init__(self,token):
        self.base=f'https://api.telegram.org/bot{token}/'
        self.transport=None

    def defer(self,method,params=None,timeout=5,on_done=None):
        timeout=fast_engine.telegram_timeout(method,params,timeout)
        if self.transport is None:return False
        self.transport.defer(self.base+method,params,timeout,on_done)
        return True

    def call(self,method,params=None,timeout=5):
        timeout=fast_engine.telegram_timeout(method,params,timeout)
        if self.transport is not None:
            try:out=self.transport.call(self.base+method,params,timeout)
            except Exception as exc:raise TelegramError('TELEGRAM_NETWORK_OR_TIMEOUT') from exc
            if not out.get('ok'):raise TelegramError(out.get('description','Unknown Telegram API error'),out.get('error_code',0))
            return out.get('result')
        payload=json.dumps(params or {},ensure_ascii=False).encode('utf-8')
        req=urllib.request.Request(self.base+method,data=payload,headers={'Content-Type':'application/json'},method='POST')
        try:
            with urllib.request.urlopen(req,timeout=timeout) as rsp: out=json.load(rsp)
        except urllib.error.HTTPError as exc:
            try:out=json.loads(exc.read().decode('utf-8'))
            except Exception:raise TelegramError(str(exc),exc.code) from exc
        except Exception as exc:raise TelegramError(str(exc)) from exc
        if not out.get('ok'):raise TelegramError(out.get('description','Unknown Telegram API error'),out.get('error_code',0))
        return out.get('result')

    def send_document(self,chat_id,filename,payload,timeout=30,caption='Экспорт построчных финансов (CSV.GZ)'):
        boundary='----perepravafinance21'+str(int(time.time()*1000000))
        fields={'chat_id':str(chat_id),'caption':caption}
        buf=io.BytesIO()
        for k,v in fields.items():
            buf.write(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
        buf.write((f'--{boundary}\r\nContent-Disposition: form-data; name="document"; filename="{filename}"\r\n'
                   'Content-Type: application/gzip\r\n\r\n').encode('utf-8'))
        buf.write(payload)
        buf.write(f'\r\n--{boundary}--\r\n'.encode('ascii'))
        req=urllib.request.Request(self.base+'sendDocument',data=buf.getvalue(),
                                   headers={'Content-Type':f'multipart/form-data; boundary={boundary}'},method='POST')
        try:
            with urllib.request.urlopen(req,timeout=timeout) as rsp: result=json.load(rsp)
        except Exception as exc:raise TelegramError(str(exc)) from exc
        if not result.get('ok'):raise TelegramError(result.get('description','Document failed'))

    def send_document_from_path(self, chat_id, filename, file_path, timeout=90,
                                caption='☁️ Резервные данные MEGA'):
        """Stream multipart upload from disk instead of copying 40 MB repeatedly.

        A bounded file is fully present before the Telegram request begins.
        This method never retains the entire SQLite archive in RAM.
        """
        path = Path(file_path)
        size = path.stat().st_size
        if not 0 < size <= 40*1024*1024:
            raise TelegramError('TELEGRAM_DOCUMENT_SIZE_INVALID')
        safe_name = re.sub(r'[^a-zA-Z0-9_.-]', '_', str(filename))[-100:] or 'archive.gz'
        boundary = '----pereprava-mega-' + str(time.time_ns())
        prefix = (f'--{boundary}\r\n'
                  f'Content-Disposition: form-data; name="chat_id"\r\n\r\n{chat_id}\r\n'
                  f'--{boundary}\r\n'
                  f'Content-Disposition: form-data; name="caption"\r\n\r\n{caption}\r\n'
                  f'--{boundary}\r\n'
                  f'Content-Disposition: form-data; name="document"; filename="{safe_name}"\r\n'
                  'Content-Type: application/octet-stream\r\n\r\n').encode('utf-8')
        suffix = f'\r\n--{boundary}--\r\n'.encode('ascii')
        url = urllib.parse.urlsplit(self.base)
        connection = http.client.HTTPSConnection(url.hostname, timeout=timeout)
        try:
            connection.putrequest('POST', url.path + 'sendDocument')
            connection.putheader('Content-Type', 'multipart/form-data; boundary=' + boundary)
            connection.putheader('Content-Length', str(len(prefix)+size+len(suffix)))
            connection.endheaders()
            connection.send(prefix)
            with path.open('rb') as f:
                for chunk in iter(lambda: f.read(256*1024), b''):
                    connection.send(chunk)
            connection.send(suffix)
            response = connection.getresponse()
            raw = response.read(262144)
            try:
                result = json.loads(raw)
            except (ValueError, UnicodeError):
                raise TelegramError('TELEGRAM_RESPONSE_INVALID') from None
            if not result.get('ok'):
                raise TelegramError(result.get('description', 'TELEGRAM_SEND_FAILED'),
                                    result.get('error_code', response.status))
            return result.get('result')
        except (OSError, http.client.HTTPException) as exc:
            raise TelegramError('TELEGRAM_NETWORK_OR_TIMEOUT') from exc
        finally:
            connection.close()

    def download_file(self,file_path,destination,limit=restore.MAX_ARCHIVE_BYTES,timeout=45):
        # `file_path` is provided only by Telegram getFile, never by message text.
        if not isinstance(file_path,str) or not file_path or file_path.startswith('/') or '..' in file_path.split('/'):
            raise restore.RestoreError('Telegram вернул некорректный путь файла.')
        url='https://api.telegram.org/file/bot'+BOT_TOKEN+'/'+urllib.parse.quote(file_path,safe='/')
        req=urllib.request.Request(url)
        try:
            with urllib.request.urlopen(req,timeout=timeout) as source,open(destination,'xb') as output:
                transferred=0
                while True:
                    block=source.read(256*1024)
                    if not block:break
                    transferred+=len(block)
                    if transferred>limit:raise restore.RestoreError('Файл больше лимита 50 МБ.')
                    output.write(block)
        except (OSError,urllib.error.URLError) as exc:
            raise restore.RestoreError('Не удалось скачать файл из Telegram: '+str(exc)[:120]) from exc
        if not transferred:raise restore.RestoreError('Telegram прислал пустой файл.')
        return transferred

TG=Telegram(BOT_TOKEN)

def _forward_panel_changed(cid):
    # Mini App fetches its journal on navigation/refresh. No Telegram panel.
    return None


def _linked_panel_changed(cid):
    return None

FWD_ENGINE=ForwardEngine(FWD,STORE,TG,MEGA.mark_dirty,_linked_panel_changed)

# Lazily constructed tenant contexts. Ordinary finance uses the actual Telegram
# chat_id as the database key. Only configuration uses the tenant's own registry.
_TENANT_DIRECTORY=None
_TENANT_DIRECTORY_KEY=None
_TENANT_CONTEXTS=render_memory.Cache(128)
_AUTO_CHAT_CHECKED=set()   # group/user pairs inspected this process; no polling

def _background_group_claim(cid,uid,chat,force=False):
    if uid<=0 or cid>=0:return
    existing=chat_owner(cid)
    if existing is not None and (existing!=uid or not force):return
    pair=(cid,uid,bool(force))
    if pair in _AUTO_CHAT_CHECKED:return
    if len(_AUTO_CHAT_CHECKED)>2048:_AUTO_CHAT_CHECKED.clear()
    _AUTO_CHAT_CHECKED.add(pair)
    expected_tg=TG;expected_store=STORE
    expected_dir=tenant_directory();expected_rules=tenant_rules(uid)
    expected_mega=MEGA
    def check():
        # Telegram and store objects are captured to avoid touching a new
        # generation's state after a test reload / hot module replacement.
        try:
            if TG is not expected_tg or STORE is not expected_store:return
            now=chat_owner(cid)
            if now is not None and (now!=uid or not force):return
            if _register_group_verified(cid,uid,chat,notify=False,
                    _tg=expected_tg,_directory=expected_dir,
                    _rules=expected_rules,_mega=expected_mega):
                LOG.info('Group auto-connected chat=%s account=%s',cid,uid)
        except Exception:
            LOG.exception('Group auto-discovery failed chat=%s',cid)
    threading.Thread(target=check,daemon=True,name=f'chat-discovery-{cid}').start()

def legacy_rules():
    # In normal Render deployments FWD is exactly this owner's store. Some
    # isolated unit tests replace STORE and OWNER_ID independently: keep their
    # separate directory rather than accidentally opening live data/ files.
    if int(FWD.owner_id)==int(OWNER_ID) and Path(FWD.root)==Path(STORE.root):
        return FWD
    return _tenant_context(OWNER_ID)['rules']

def tenant_directory():
    global _TENANT_DIRECTORY,_TENANT_DIRECTORY_KEY
    legacy=legacy_rules()
    key=(str(STORE.root),int(OWNER_ID),id(legacy))
    if _TENANT_DIRECTORY_KEY!=key:
        _TENANT_DIRECTORY=TenantDirectory(STORE.root,OWNER_ID,legacy)
        _TENANT_DIRECTORY_KEY=key
    return _TENANT_DIRECTORY

def _tenant_context(uid):
    uid=int(uid);key=(str(STORE.root),id(STORE),uid)
    ctx=_TENANT_CONTEXTS.get(key)
    if ctx is None:
        rules=ForwardStore(STORE.root,uid)
        if uid!=OWNER_ID:rules.include_historical=False
        ctx=_TENANT_CONTEXTS.setdefault(key,{'rules':rules})
    return ctx

def tenant_rules(uid):
    uid=int(uid)
    return legacy_rules() if uid==OWNER_ID else _tenant_context(uid)['rules']

def chat_owner(cid):
    return tenant_directory().owner(cid)

def system_group_access(cid):
    """Active confirmed group, never another user's private chat or a channel."""
    if not OWNER_ID or int(cid)>=0:return False
    rules=system_routes();cid=int(cid)
    if cid in rules._disabled():return False
    entry=rules.catalog_cache.get(cid)
    if entry is None:
        rules.catalog_status(cid);entry=rules.catalog_cache.get(cid)
    return bool(entry and entry[1] in ('group','supergroup') and entry[2]=='seen')


def chat_rules(cid,*,owner=...):
    if owner is ...:
        owner=chat_owner(cid)
        if system_group_access(cid) and (not owner or not tenant_rules(owner).registered(cid)):return system_routes()
    return tenant_rules(owner) if owner else None

def tenant_engine(uid):
    uid=int(uid)
    if uid==OWNER_ID:
        if legacy_rules() is FWD and getattr(FWD_ENGINE,'fin',None) is STORE:return FWD_ENGINE
        key=(str(STORE.root),id(STORE),uid)
        ctx=_TENANT_CONTEXTS.setdefault(key,{'rules':legacy_rules()})
        if 'engine' not in ctx:ctx['engine']=ForwardEngine(legacy_rules(),STORE,TG,MEGA.mark_dirty,_linked_panel_changed)
        return ctx['engine']
    ctx=_tenant_context(uid)
    rules=ctx['rules']
    if 'engine' not in ctx:
        ctx['engine']=ForwardEngine(rules,STORE,TG,MEGA.mark_dirty,_linked_panel_changed)
    return ctx['engine']

def chat_engine(cid):
    """ONE Render OWNER_ID controls forwarding for ALL admitted chats.

    Tenant ownership only controls group finance management, never routing.
    """
    return tenant_engine(OWNER_ID) if OWNER_ID else None


def effective_finance_mode(cid,rules=None):
    scope=STORE.finance_id(cid)
    rules=tenant_rules(scope) if scope!=int(cid) else (rules if rules is not None else chat_rules(cid))
    return rules.finance_mode(scope) if rules is not None else 'off'


def forwarding_config_pair(src,dst):
    """Explicit new settings follow the effective shared account; old private routes stay dormant."""
    src,dst=int(src),int(dst);peer=shared_peer();root=int(OWNER_ID or 0)
    if peer:
        if {src,dst}=={root,peer}:return None
        if src==peer:src=root
        if dst==peer:dst=root
    return src,dst


def unified_routes(cid):
    # Route configuration is read from the canonical source, but delivery
    # records and Telegram copyMessage always retain the real source chat.
    rules=system_routes();cid=int(cid);peer=shared_peer();root=int(OWNER_ID or 0)
    if not rules.registered(cid):return []
    if not peer:return [r for r in rules.routes_fast(cid) if rules.registered(int(r['dest_chat']))]
    family={root,peer}
    source=root if cid in family else cid
    rows={int(r['dest_chat']):dict(r) for r in rules.routes_fast(source) if rules.registered(int(r['dest_chat']))}
    if cid in family:
        # One physical message in each account, never a second finance row.
        for dest in family:rows.pop(dest,None)
        dest=peer if cid==root else root
        if rules.registered(dest):rows[dest]={'dest_chat':dest,'normal_enabled':1,'finance_enabled':0}
    elif family.intersection(rows):
        # Old independent routes to the secondary account remain inactive in
        # unified mode. Never import a formerly private route into owner's DB.
        configured=rows.get(root,{})
        normal=bool(configured.get('normal_enabled'))
        financial=bool(configured.get('finance_enabled'))
        for d in family:rows.pop(d,None)
        if not normal and not financial:return list(rows.values())
        if rules.registered(root):rows[root]={'dest_chat':root,'normal_enabled':int(normal),'finance_enabled':int(financial)}
        if rules.registered(peer):
            # A conditional normal mirror is filtered by schedule() for nonfinance input.
            rows[peer]={'dest_chat':peer,'normal_enabled':int(normal),'finance_enabled':0,'finance_mirror':int(financial)}
    return list(rows.values())


def refresh_shared_peer(cid):
    # Shared business data is already committed; no legacy panel refresh task.
    return None


def system_routes():
    return legacy_rules()

def forwarding_owner(uid):
    # System co-owner role. Telegram chat identity and storage IDs remain real.
    uid=int(uid or 0)
    if uid<=0 or not OWNER_ID:return False
    return uid==OWNER_ID or uid==system_routes().owner_binding()[0]


def shared_peer():
    return system_routes().owner_binding()[1] if OWNER_ID else 0


def business_id(cid):
    cid=int(cid)
    if cid<=0 or not OWNER_ID or cid==OWNER_ID:return cid
    return int(OWNER_ID) if shared_peer()==cid else cid

# The scope resolver never rewrites actual Telegram IDs. Only finance and
# explicit durable preferences resolve to the owner's physical file.
STORE.scope_resolver=business_id
STORE.primary_resolver=lambda:OWNER_ID

OWNER_SHARED_ON='👥 Как владелец'
OWNER_SHARED_OFF='👥 Отдельный контур'
OWNER_SCOPE_BUTTONS={OWNER_SHARED_ON,OWNER_SHARED_OFF}


def system_owner(uid):
    return forwarding_owner(uid)

def system_private(cid,uid):
    return int(cid)>0 and int(cid)==int(uid) and system_owner(uid)

def same_owner_domain(a,b):
    if a is None or b is None:return False
    if int(a)==int(b):return True
    # A different pair can share authority only if one is the fixed owner.
    if int(a)==OWNER_ID:return system_owner(b)
    if int(b)==OWNER_ID:return system_owner(a)
    return False

def system_owner_ids():
    if not OWNER_ID:return set()
    other=system_routes().owner_binding()[0]
    return {int(OWNER_ID),other}-{0}


def remember_for_system_owner(cid, chat, sender=None, *, source='message'):
    """Register a Telegram-confirmed chat in the sole owner's forwarding list.

    A received Telegram update proves the bot can see this chat. The catalogue
    is NOT a forwarding command: all routes stay OFF until OWNER_ID enables one.
    Called once per new chat/rename, cached on all subsequent messages.
    """
    if not OWNER_ID or not cid:return False
    sender=sender or {}
    kind=chat.get('type') or ('private' if int(cid)>0 else 'supergroup')
    if kind not in ('private','group','supergroup','channel'):return False
    if kind=='private':
        name=' '.join(str(sender.get(k) or '') for k in ('first_name','last_name')).strip()
        old=system_routes().catalog_cache.get(int(cid))
        label=('@'+sender['username'] if sender.get('username') else name) or (old[0] if old else f'Пользователь {cid}')
    else:
        old=system_routes().catalog_cache.get(int(cid)) or system_routes().observed_cache.get(int(cid))
        label=str(chat.get('title') or (old[0] if old else f'Группа {cid}'))
    if system_routes().catalog_seen(cid,label,kind):
        MEGA.mark_dirty()
        return True
    return False

def tenant_peer(uid):
    uid=int(uid)
    if system_owner(uid):return PEER
    ctx=_tenant_context(uid)
    rules=ctx['rules']
    if 'peer' not in ctx:
        ctx['peer']=PeerKeepalive(rules,uid)
    return ctx['peer']

def tenant_mega_view(uid):
    """Only expose per-account pending critical events in a personal screen."""
    class _View:
        def critical_status(self):
            status={'active':bool(getattr(MEGA,'critical_worker',None)),
                    'enabled':bool(getattr(MEGA,'enabled',False)),
                    'pending':0,'last_uploaded':0}
            try:
                from critical_sql import pending as _pending
                for module in ('finance','forwarding','ui'):
                    path=Path(STORE.root)/f'chat_{int(uid)}'/f'{module}.sqlite3'
                    if not path.is_file():continue
                    with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True,timeout=0.25)) as db:
                        if db.execute("SELECT 1 FROM sqlite_master WHERE name='critical_events'").fetchone():
                            status['pending']+=db.execute('SELECT COUNT(*) FROM critical_events').fetchone()[0]
            except (sqlite3.Error,OSError):
                status['pending']='недоступно'
            return status
    return _View()

def can_manage(cid,uid,chat_type='private'):
    cid,uid=int(cid),int(uid)
    if chat_type=='private':return cid==uid
    if system_owner(uid) and system_group_access(cid):return True
    owner=chat_owner(cid)
    return same_owner_domain(owner,uid) and tenant_rules(owner).registered(cid)



def _file_sha256(path):
    h=hashlib.sha256()
    with open(path,'rb') as src:
        for chunk in iter(lambda:src.read(1024*1024),b''):
            h.update(chunk)
    return h.hexdigest()


def _restore_status(cid, message, *,preview=None):
    RESTORE_STATUS[cid]={'text':message,'preview':preview}
    if mini_app.MENU_CAPTURE.get() is None:
        suffix='\n\n/restore_confirm — подтвердить; /restore_cancel — отменить.' if preview else ''
        if preview and RESTORE_PENDING.get(cid,{}).get('scope')=='choose_source':suffix+='\n/restore_chat ID — выбрать исходный чат; /restore_all — весь архив (владелец).'
        deferred_call('sendMessage',{'chat_id':cid,'text':message+suffix})
    try:
        if STORE.panel(cid)['view_screen']!='restore':
            STORE.update_panel(cid,view_screen='restore')
        render(cid,force_keyboard=True)
    except Exception:
        LOG.exception('Restore status UI failed, cid=%s',cid)


def _expire_restore_preview(cid,deadline):
    # Claim only this unconfirmed preview, never a restore already admitted.
    with RESTORE_MUTEX:
        job=RESTORE_PENDING.get(cid)
        if not job or job['expires']!=deadline or cid in RESTORE_BUSY or time.monotonic()<deadline:return
        RESTORE_PENDING.pop(cid,None);RESTORE_STATUS.pop(cid,None)
    Path(job['path']).unlink(missing_ok=True)
    # Do not replace another menu that the user may have opened meanwhile.
    if STORE.panel(cid).get('view_screen')=='restore':
        render(cid,notice='Время подтверждения истекло. База не изменена.')


def _release_restore(cid):
    with RESTORE_MUTEX:
        RESTORE_BUSY.discard(cid)
        RESTORE_ACTIVE_JOBS.pop(cid,None)
    job=RESTORE_PENDING.get(cid)
    if job and isinstance(TG,Telegram) and TG.transport:
        deadline=job['expires'];TG.transport.later(max(0,deadline-time.monotonic()),lambda:_expire_restore_preview(cid,deadline))
    # Preliminary review was rendered while busy; now repaint the keyboard
    # to expose "Restore from this file" without a second reply to the document.
    try:
        if STORE.panel(cid).get('view_screen')=='restore':
            render(cid,force_keyboard=True)
    except Exception:
        LOG.exception('Restore preview repaint failed, chat=%s',cid)


def _stage_restore(cid, uid, chat_type, filename, file_id):
    """Only a manual restore request triggers heavy work; never the finance path."""
    stage_dir=Path(DATA_DIR)/'_restore_tmp'
    stage_dir.mkdir(parents=True,exist_ok=True)
    source=None;unpacked=None
    try:
        restore.file_format(filename)
        source=stage_dir/('upload_'+os.urandom(12).hex())
        info=TG.call('getFile',{'file_id':file_id},timeout=12)
        if not isinstance(info,dict) or not info.get('file_path'):
            raise restore.RestoreError('Telegram не разрешил скачать этот документ.')
        if int(info.get('file_size') or 0)>restore.MAX_ARCHIVE_BYTES:
            raise restore.RestoreError('Telegram-файл превышает 50 МБ.')
        TG.download_file(info['file_path'],source)
        unpacked,kind=restore.unpack(source,filename,stage_dir)
        source.unlink(missing_ok=True);source=None
        # The owner's personal chat can restore every original chat. In a
        # group, first try just the current chat; if no finance exists there,
        # do NOT report that the entire archive is empty. Offer explicit
        # owner-only, two-step all-chat recovery instead. Keep original ids.
        personal=chat_type=='private' and system_private(cid,uid)
        business_cid=STORE.finance_id(cid)
        full_preview=restore.inspect(unpacked,kind,business_cid,True)
        has_current=business_cid in full_preview['chats']
        if personal:
            preview=full_preview
            scope='all'
        elif has_current:
            preview=restore.inspect(unpacked,kind,business_cid,False)
            scope='current'
        else:
            preview=full_preview
            scope='choose_source'
        sha=_file_sha256(unpacked)
        expires=time.monotonic()+STORE.timers(cid)['restore']
        with RESTORE_MUTEX:
            old=RESTORE_PENDING.pop(cid,None)
            RESTORE_PENDING[cid]={'path':str(unpacked),'kind':kind,'sha':sha,'business_cid':business_cid,
                'preview':preview,'full_preview':full_preview,'scope':scope,
                'sources':list(full_preview['chats']) if scope=='choose_source' else [],
                'needs_source':scope=='choose_source','source_cid':None,'source_page':0,
                'expires':expires,
                'chat':cid,'private_owner':scope=='all','uid':uid}
        if old:Path(old['path']).unlink(missing_ok=True)
        if scope=='choose_source':
            text=(f'⚠️ Для текущего чата ({cid}) в архиве финансовых операций нет.\n'
                  f'Но архив не пустой: найдено {len(full_preview["chats"])} чатов с операциями.\n\n'
                  'Выберите в нижнем меню «📥 Чат …», чтобы восстановить ТОЛЬКО '
                  'его операции В ТЕКУЩИЙ чат, сохраняя защиту от дублей.\n'
                  'Или выберите «🌐 Весь архив», чтобы восстановить все исходные чаты '
                  'со своими прежними идентификаторами.\n'
                  'Оба варианта требуют отдельного подтверждения.')
        else:
            chat_count=len(preview['chats'])
            text=(f'✅ Архив распознан: {preview["kind"]}.\n'
                  f'Имя: {Path(filename).name[:100]}\n'
                  f'Найдено записей: {preview["records"]}; чатов: {chat_count}; '
                  f'из них нулевых: {preview["zero_records"]}.\n'
                  +('Восстанавливаются ИСХОДНЫЕ чаты из архива.\n' if scope=='all' else
                    'Сейчас выбран только текущий чат.\n')
                  +'Совпадающие операции пропускаются. Существующие записи не удаляются.\n'
                  'Задачи, настройки и другие старые модули НЕ восстанавливаются.\n'
                  'Подтвердите в пределах настроенного времени или отмените.')
            if scope=='current' and len(full_preview['chats'])>1:
                text+='\nМожно выбрать «🌐 Весь архив», чтобы восстановить другие чаты отдельно.'
        if scope=='all' and len(preview['chats'])<=12:
            text+='\nЧаты архива: '+', '.join(map(str,preview['chats']))
        _restore_status(cid,text,preview=preview)
        unpacked=None
    except (restore.RestoreError,ValueError,sqlite3.DatabaseError) as exc:
        _restore_status(cid,'❌ Восстановление не начато: '+str(exc)[:500])
    except Exception as exc:
        LOG.exception('Restore stage failed cid=%s',cid)
        _restore_status(cid,'❌ Не удалось проверить файл. Операции не изменены.')
    finally:
        if source:source.unlink(missing_ok=True)
        if unpacked:unpacked.unlink(missing_ok=True)
        _release_restore(cid)


def _apply_restore(cid,job):
    path=Path(job['path'])
    try:
        if _file_sha256(path)!=job['sha']:
            raise restore.RestoreError('Файл изменился после предварительной проверки.')
        if job['scope']=='choose_source':
            raise restore.RestoreError('Сначала выберите исходный чат.')
        if job['scope']=='all' and not system_private(cid,job['uid']):
            raise restore.RestoreError('Чужие базы нельзя восстанавливать без прав администратора.')
        physical=STORE.physical_storage()
        scope=int(job.get('business_cid',STORE.finance_id(cid)))
        if job['scope']!='all' and business_id(cid)!=scope:raise restore.RestoreError('Контур изменился. Повторите предварительную проверку.')
        outcome=restore.perform(physical,path,job['kind'],scope,job['scope']=='all',
            source_cid=job['source_cid'] if job['scope']=='mapped' else None)
        msg=(f'♻️ Восстановление: в архиве {outcome["total"]} записей; '
             f'добавлено денежных {outcome["inserted"]}, '
             f'нулевых архивировано {outcome["zero"]}, '
             f'совпадений пропущено {outcome["skipped"]}; '
             f'чатов {len(outcome["chats"])}; '
             f'по статьям распределено {outcome["categorized"]}. '
             + ('Все записи уже были восстановлены. ' if not outcome['inserted'] and not outcome['zero'] else '')
             + 'Старые данные не удалялись.')
        RESTORE_STATUS.pop(cid,None)
        tenant_rules(cid).refresh_historical()
        msg+=mini_recovery.snapshot_notice(mini_recovery.request_snapshot(__import__(__name__)))
        open_dashboard(cid,reset=True,force_keyboard=True,notice=msg)
        deferred_call('sendMessage',{'chat_id':cid,'text':msg})
    except Exception as exc:
        LOG.exception('Restore apply failed, chat=%s',cid)
        _restore_status(cid,'❌ Восстановление прервано: '+str(exc)[:350]+
                        '\nПовторное подтверждение недоступно: ответьте на файл и повторите. '
                        'Уже импортированные строки не задваиваются.')
    finally:
        path.unlink(missing_ok=True)
        _release_restore(cid)


def restore_menu_action(cid,uid,txt,reply=None,chat_type=None):
    if txt in ('♻️ Восстановить из файла','/restore'):
        doc=(reply or {}).get('document') if isinstance(reply,dict) else None
        if not doc:
            _restore_status(cid,'Ответьте на сообщение с файлом Telegram (функция «Ответить») '
                'и нажмите «♻️ Восстановить из файла».\n\n'
                'Поддерживаются .gz (с проверкой SQLite/финансового CSV), .sqlite3.gz, .sqlite3.gz.part001of001, .sqlite3, .db, .csv.gz. '
                'Имя ДО расширения может быть любым.')
            return True
        try:
            filename=str(doc.get('file_name') or '')
            restore.file_format(filename)
            file_id=doc.get('file_id')
            if not isinstance(file_id,str) or not file_id:
                raise restore.RestoreError('Документ без file_id.')
            if int(doc.get('file_size') or 0)>restore.MAX_ARCHIVE_BYTES:
                raise restore.RestoreError('Слишком большой файл (лимит 50 МБ).')
            with RESTORE_MUTEX:
                if RESTORE_BUSY:
                    raise restore.RestoreError('Восстановление уже обрабатывается. Дождитесь результата.')
                RESTORE_BUSY.add(cid)
                old=RESTORE_PENDING.pop(cid,None)
            if old:Path(old['path']).unlink(missing_ok=True)
            _restore_status(cid,'⏳ Проверяю расширение, содержимое SQLite/GZIP и доступные операции. '
                                'Существующие базы пока не изменяются.')
            threading.Thread(target=_stage_restore,args=(cid,uid,chat_type,filename,file_id),
                             daemon=True,name=f'finance-restore-preview-{cid}').start()
        except restore.RestoreError as exc:
            _restore_status(cid,'❌ '+str(exc))
        return True
    if txt in ('◀️ Источники','Источники ▶️'):
        with RESTORE_MUTEX:
            job=RESTORE_PENDING.get(cid)
            if job and job['uid']==uid and job['scope']=='choose_source' and cid not in RESTORE_BUSY:
                maxpage=max(0,(len(job['sources'])-1)//12)
                delta=-1 if txt=='◀️ Источники' else 1
                job['source_page']=max(0,min(maxpage,job['source_page']+delta))
        render(cid,force_keyboard=True)
        return True
    choice=re.fullmatch(r'📥 Чат (-?\d+)',txt)
    if choice:
        source_id=int(choice.group(1))
        with RESTORE_MUTEX:
            job=RESTORE_PENDING.get(cid)
            if (not job or job['uid']!=uid or job['scope']!='choose_source'
                or cid in RESTORE_BUSY or time.monotonic()>job['expires']
                or source_id not in job['sources']):
                job=None
            else:
                job['source_cid']=source_id
                job['needs_source']=False
                job['scope']='mapped'
                total=job['full_preview']['chat_counts'][source_id]
                zero=job['full_preview']['chat_zero_counts'].get(source_id,0)
                job['preview']={**job['full_preview'], 'records':total,
                                'zero_records':zero, 'chats':[cid]}
        if job:
            _restore_status(cid,
                f'📥 Выбран исходный чат {source_id}.\n'
                f'Финансовых записей: {total}; из них нулевых: {zero}.\n'
                f'Они будут добавлены в ТЕКУЩИЙ чат {cid}, а не в исходный.\n'
                'Дубликаты пропускаются. Нажмите «✅ Подтвердить восстановление».')
        return True
    if txt=='🌐 Весь архив':
        if not system_private(cid,uid):
            _restore_status(cid,'Восстановление всех чатов доступно только администратору сервиса. Выберите источник для своей базы.')
            return True
        with RESTORE_MUTEX:
            job=RESTORE_PENDING.get(cid)
            if cid in RESTORE_BUSY or not job or job['uid']!=uid or time.monotonic()>job['expires']:
                job=None
            elif job['scope']!='all':
                job['scope']='all'
                job['source_cid']=None
                job['needs_source']=False
                job['private_owner']=True
                job['preview']=job['full_preview']
        if not job:
            _restore_status(cid,'Нужно снова ответить на архив и нажать «♻️ Восстановить из файла».')
            return True
        preview=job['preview']
        _restore_status(cid,
            f'🌐 Выбрано восстановление ВСЕГО архива в исходные чаты.\n'
            f'Операций: {preview["records"]}; чатов: {len(preview["chats"])}.\n'
            'Операции не будут перенесены в текущий чат вместо исходного.\n'
            'Существующие записи не удаляются, дубликаты пропускаются.\n'
            'Нажмите «✅ Подтвердить восстановление» для запуска.')
        return True
    if txt=='❌ Отмена восстановления':
        with RESTORE_MUTEX:
            is_busy=cid in RESTORE_BUSY
            job=RESTORE_PENDING.pop(cid,None) if not is_busy else None
        if is_busy:
            _restore_status(cid,'⏳ Операция уже выполняется; дождитесь результата.')
            return True
        if job:Path(job['path']).unlink(missing_ok=True)
        RESTORE_STATUS.pop(cid,None)
        open_dashboard(cid,force_keyboard=True,notice='Восстановление отменено. База не изменена.')
        if mini_app.MENU_CAPTURE.get() is None:deferred_call('sendMessage',{'chat_id':cid,'text':'Восстановление отменено. База не изменена.'})
        return True
    if txt in ('✅ Подтвердить восстановление','♻️ Восстановить из этого файла'):
        with RESTORE_MUTEX:
            if RESTORE_BUSY:
                in_progress=True;job=None
            else:
                in_progress=False
                job=RESTORE_PENDING.get(cid)
                if job and time.monotonic()<=job['expires'] and job['uid']==uid and job['scope']!='choose_source':
                    RESTORE_PENDING.pop(cid,None)
                    RESTORE_BUSY.add(cid)
                    RESTORE_ACTIVE_JOBS[cid]=job
                else:
                    job=None
        if in_progress:
            _restore_status(cid,'⏳ Восстановление уже выполняется.')
        elif not job:
            _restore_status(cid,'Нет действительного подтверждения. Ответьте на файл и нажмите восстановление.')
        else:
            _restore_status(cid,'⏳ Переношу операции в отдельные базы чатов. '
                                 'Каждый чат подтверждается своей SQL-транзакцией.')
            threading.Thread(target=_apply_restore,args=(cid,job),daemon=True,
                             name=f'finance-restore-apply-{cid}').start()
        return True
    return False

def today():return datetime.now(TZ).date().isoformat()
def finance_day(message):return datetime.fromtimestamp(message.get('date',time.time()),TZ).date().isoformat()

def parse_message_finance(cid,txt):
    """Fast parse for ordinary text; only no-currency finance needs one UI lookup.

    User may switch active day-panel currency. If they then write `100 продукты`,
    it is recorded in that selected currency. Explicit `100 USD` never checks UI.
    """
    values=parse_financial_message(txt,allow_legacy=FINANCE_LEGACY_INPUT)
    if not values:return ()
    # Explicit currency always wins; don't query UI on every normal finance input.
    if explicit_currency(txt):return values
    current=STORE.panel(cid).get('currency') or 'ARS'
    if current=='ARS':return values
    return parse_financial_message(txt,default_currency=current,allow_legacy=FINANCE_LEGACY_INPUT)


def finance_review(cid,mid,reason,txs=(),*,edited=False):
    """Inform the sender; correcting the original text uses its existing UID.
    Do not store incomplete finance or start an outbox/confirmation queue.
    """
    text='⚠️ '+reason+'. '+('Предыдущая запись не изменена. ' if edited else 'Операция не записана. ')
    if txs:
        tx=txs[0];v=abs(tx.amount_minor);amount=str(v//100)+(f'.{v%100:02d}' if v%100 else '')
        text+='Первое число: '+('+' if tx.amount_minor>0 else '−' if tx.amount_minor<0 else '')+amount+' '+tx.currency+'. '
    text+='Уточните сумму в исходном сообщении (например, −1500,50 ARS продукты).'
    deferred_call('sendMessage',{'chat_id':cid,'text':text,'reply_to_message_id':mid})


def store_message_finance(cid,key,day,txs,mid):
    """One-row legacy fast path, one atomic SQL connection for multi-currency."""
    if not txs:return 0
    active=STORE.finance_id(cid)
    if int(cid)>0 and STORE.scope_resolver and system_routes().was_shared_actor(cid):
        inactive=(OWNER_ID if active==int(cid) else int(cid))
        raw=STORE.physical_storage()
        if inactive and raw._file(inactive).is_file() and raw.message_transactions(inactive,key):return 0
    if len(txs)==1:return int(STORE.add_transaction(cid,key,day,txs[0],mid)[0])
    return STORE.add_transactions(cid,key,day,txs,mid)[0]


def rows_as_transactions(rows):
    return tuple(Transaction(int(r['amount_minor']),r['currency'],r['note'],bool(r['ambiguous']))
                 for r in sorted(rows,key=lambda r: 1 if not re.search(r':p[2-4]$',r['event_key'])
                                      else int(r['event_key'].rsplit('p',1)[-1])))


def auth(user_id):
    # Legacy helper remains for service-only operations, NOT ordinary /start.
    return system_owner(user_id)

def safe_call(method,params=None):
    # Prevent Telegram 400 'chat not found' retries to the reserved chat_id 0.
    # Negative group IDs and valid @channel destinations remain supported.
    cid=(params or {}).get('chat_id')
    if cid is not None and str(cid).strip().lstrip('+-').isdigit() and int(cid)==0:
        LOG.warning('Telegram %s skipped: invalid chat_id=0',method)
        return None
    try:return TG.call(method,params)
    except TelegramError as exc:
        LOG.warning('Telegram %s chat_id=%s: %s',method, (params or {}).get('chat_id', 'n/a'),exc)
        return None


def deferred_call(method,params,on_done=None):
    # Runtime shares the aiohttp connection pool; local emulators remain synchronous.
    if isinstance(TG,Telegram) and TG.defer(method,params,on_done=on_done):return True
    result=safe_call(method,params)
    if on_done is not None:on_done(bool(result))
    return result


def panel_write(cid,text,markup,force_keyboard=False,*,generation=None,bump=False,on_published=None,remote=False,panel=None,keyboard_only=False):
    """Edit the current information panel; replace its keyboard only when necessary."""
    capture=mini_app.MENU_CAPTURE.get()
    if capture is not None and capture["cid"]==cid:
        capture.update(text=text,markup=markup)
        return None  # Web render: no Telegram message or publication generation.
    return None  # Never publish legacy panels in this edition.


def render(cid,*,force_keyboard=False,notice='',generation=None,bump=False,bump_after=False,on_published=None,keyboard_only=False,anchor=None):
    capture=mini_app.MENU_CAPTURE.get()
    if capture is None or capture.get('cid')!=cid:return None
    if generation is None:generation=0 if capture is not None and capture["cid"]==cid else PANEL_UI.begin(STORE,cid)
    started=time.perf_counter()
    panel=STORE.panel(cid)
    admin_id=chat_owner(cid)
    rules=chat_rules(cid,owner=admin_id)
    screen=panel.get('view_screen') or 'day'
    day=panel.get('view_date') or today()
    currency=panel.get('currency') or ''
    if screen in ('day','day_full'):
        finance_mode=effective_finance_mode(cid,rules) if rules is not None else 'off'
        view_mode=STORE.currency_view_mode(cid,currency or 'ARS',finance_mode) if finance_mode!='off' else 'visible'
        if screen=='day' and view_mode=='compact':
            text,markup=ui.compact_balance_view(STORE,cid,day,currency)
        else:
            text,markup,cc=ui.dashboard(STORE,cid,day,currency,panel.get('page') or 0,
                                          panel.get('currency_page') or 0,notice,owner_id=None,style=panel.get('operation_style',4),single_line=panel.get('operation_single_line',0),line_width=panel.get('operation_line_width',ui.OP_LINE_WIDTH),bold=panel.get('operation_bold',-1),panel=panel)
            if cc!=currency:
                STORE.update_panel(cid,currency=cc);panel['currency']=cc
    elif screen=='business_modes':
        rows=[[reminders.FINANCE,reminders.REMINDERS]]
        if forwarding_owner(cid):rows.append([reminders.FORWARD,'💰 Финансы чатов'])
        unified=shared_peer()
        if int(cid)!=OWNER_ID and system_owner(cid):rows.append([OWNER_SHARED_OFF if unified==cid else OWNER_SHARED_ON])
        description='Общий контур владельца активен.' if unified and int(cid) in (OWNER_ID,unified) else 'Выберите бизнес-модуль.'
        text,markup='🧭 <b>Режимы</b>\n'+description,ui.keyboard(rows+[['🏠 Сегодня']])
    elif screen=='reminder':
        text,markup='⏰ <b>Напоминалка</b>\nУправление — кнопками под карточкой напоминаний. Чтобы записать финансовую операцию, переключитесь в Финансы.',ui.keyboard([[reminders.REMINDERS,reminders.FINANCE],[reminders.HOME]])
    elif screen=='month':
        month=panel.get('menu_month') or day[:7]
        text,markup=ui.month_finance_view(STORE,cid,month,currency,panel.get('page') or 0,panel=panel)
    elif screen=='reserve':
        text,markup=ui.reserve_view(STORE,cid,currency,panel.get('reserve_page') or 0,panel=panel)
    elif screen=='reserve_item':
        current=STORE.state(cid,admin_id) or {}
        rec=STORE.reserve_one(cid,currency,current.get('category_id') or 0)
        if not rec:return set_screen(cid,'reserve')
        text,markup=ui.reserve_item_view(rec)
    elif screen=='reserve_delete_confirm':
        current=STORE.state(cid,admin_id) or {}
        rec=STORE.reserve_one(cid,currency,current.get('category_id') or 0)
        if not rec:return set_screen(cid,'reserve')
        text=(f'🗑 Удалить Гомонок #{rec["id"]} · {escape(rec["label"])}?\n'
              f'Сумма: {ui.fmt(rec["amount_minor"])} {currency}\n'
              'Денежные операции и баланс останутся без изменений.')
        markup=ui.keyboard([['✅ Удалить резерв','❌ Отмена'],['⬅️ К Гомонку']])
    elif screen=='articles_report':
        kind=panel.get('report_kind') or 'mon'
        start=panel.get('report_start') or day
        end=panel.get('report_end') or day
        selected=STORE.report_ids(cid,admin_id) if kind=='ids' else None
        text,markup=ui.article_report_view(STORE,cid,start,end,currency,kind,
            panel.get('report_category'),panel.get('report_page') or 0,selected,panel.get('report_min'),panel.get('report_max'),panel=panel)
    elif screen=='report_filter':
        text,markup=ui.article_range_view(panel,currency,day)
    elif screen=='running':
        text,markup=ui.running_view(STORE,cid,day,currency,panel.get('running_page') or 0,
            bool(panel.get('running_reserve')),panel=panel)
    elif screen=='operations':
        text,markup=ui.operations_view(STORE,cid,day,currency,panel.get('operation_page') or 0,
                   STORE.bulk_candidates(cid,admin_id),is_today=(day==today()),panel=panel,anchor=panel.get('operation_anchor') if anchor is None else anchor)
    elif screen in ('record_edit','record_delete_confirm','assign_category'):
        state=STORE.state(cid,admin_id) or {}
        rec=STORE.transaction_by_uid(cid,state.get('record_uid') or '')
        if not rec or rec['currency']!=currency:return set_screen(cid,'operations')
        if screen=='record_edit':text,markup=ui.record_edit_view(rec)
        elif screen=='record_delete_confirm':text,markup=ui.record_delete_view(rec)
        else:text,markup=ui.category_assign_view(STORE,cid,currency)
    elif screen=='category_sort':
        state=STORE.state(cid,admin_id) or {}
        text,markup=ui.category_sort_view(STORE,cid,currency,state.get('category_id'))
    elif screen=='currency_mode':
        text,markup=ui.currency_mode_view(STORE,cid,currency)
    elif screen=='bulk_confirm':
        text,markup=ui.bulk_confirm_view(STORE.bulk_preview(cid,STORE.bulk_candidates(cid,admin_id)),bool(panel.get('operation_ascending')),bool(panel.get('summary_after')),bool(panel.get('show_ars')))
    elif screen=='fin_prompt':
        state=STORE.state(cid,admin_id) or {}
        if state.get('action')=='report_category':
            STORE.clear_state(cid,admin_id)
            return set_screen(cid,'report_category_picker',category_list_page=0)
        prompts={
            'reserve_add': ('Добавить резерв','Введите «1000 Семья» — сумма и название.'),
            'reserve_list': ('Задать гомонковые','Заменяет список выбранной валюты и включает резерв. Формат: Имя1 1000 : Имя2 5777 : 3000. Все суммы сохраняются вместе.'),
            'reserve_edit': ('Изменить резерв','Введите «ID 1000 Название» или «ID 1000», чтобы сохранить название.'),
            'reserve_delete': ('Удалить резерв','Введите ID резерва. Денежные операции не затрагиваются.'),
            'report_dates': ('Свой период','Введите «2026-11-01 2026-11-18» (максимум 367 дней).'),
            'report_from': ('С даты','Введите дату ДД.ММ.ГГГГ или ГГГГ-ММ-ДД.'),
            'report_to': ('По дату','Введите дату ДД.ММ.ГГГГ или ГГГГ-ММ-ДД.'),
            'report_min': ('От суммы расхода','Введите положительную сумму, например 1000,50; «-» без ограничения.'),
            'report_max': ('До суммы расхода','Введите положительную сумму, например 10000; «-» без ограничения.'),
            'report_ids': ('Отдельные операции','Введите ВНУТРЕННИЕ SQL-ID через пробел или запятую (до 100), а не месячные номера #. Для редактирования используйте кнопки операций.'),
            'record_change': ('✏️ Исправление записи','Исправьте сумму или описание после ✏️UID и отправьте. Без служебной строки ввод считается новой операцией.'),
            'record_date': ('📅 Изменить дату записи','Введите дату в формате ГГГГ-ММ-ДД.'),
            'reserve_change': ('✏️ Изменить Гомонок','Введите новую сумму и, при необходимости, название. Только сумма сохраняет прежнее название.'),
            'currency_add': ('➕ Другая валюта','Введите код валюты латинскими буквами: EUR, UYU, BRL, GBP...')
        }
        text,markup=ui.prompt(*prompts.get(state.get('action'),('Финансовые данные','Введите значение.')))
    elif screen=='calendar':
        ym=panel.get('menu_month') or day[:7]
        try:y,mo=map(int,ym.split('-'))
        except (ValueError,TypeError):y,mo=map(int,day[:7].split('-'))
        text,markup=ui.month_view(y,mo,day,STORE.calendar_transaction_days(cid,ym,currency or 'ARS'))
    elif screen=='currency_remove':
        text,markup=ui.currency_remove_view(STORE,cid,panel.get('currency_page') or 0)
        if notice:text+='\n'+escape(notice[:180])
    elif screen=='currencies':
        text,markup=ui.currency_view(STORE,cid,currency,panel.get('currency_page') or 0)
    elif screen=='categories':
        return open_articles(cid)
    elif screen=='report_category_picker':
        text,markup=ui.article_filter_view(STORE,cid,currency,
            panel.get('category_list_page') or 0,panel.get('report_category'))
    elif screen=='category':
        cat=STORE.category(cid,panel.get('category_id'),currency)
        if not cat:
            return open_articles(cid)
        text,markup=ui.category_details(STORE,cid,panel.get('category_id'),day,currency,
                                        panel.get('category_page') or 0,panel=panel)
    elif screen=='confirm':
        cat=STORE.category(cid,panel.get('category_id'),currency)
        if not cat:
            return open_articles(cid)
        text,markup=ui.delete_confirmation(cat)
    elif screen=='prompt':
        state=STORE.state(cid,admin_id)
        details={
          'new_name':('Новая статья расходов','Введите название статьи, например: Автомобиль.'),
          'new_words':('Ключевые слова','Введите слова через запятую, или «-», чтобы оставить пустыми.'),
          'edit_name':('Переименование статьи','Введите новое название.'),
          'edit_words':('Ключевые слова','Введите ПОЛНЫЙ новый список через запятую или «-» для очистки.'),
          'category_full_add':('➕ Новая статья · '+currency,'Введите одним сообщением: Название: слово1, слово2, слово3'),
          'category_full_edit':('✏️ Изменить статью · '+currency,'Введите новым сообщением: Название: слово1, слово2; для пустых ключей — Название:'),
        }
        text,markup=ui.prompt(*(details.get(state['action'],('Статья расходов','Введите ответ.'))
                                 if state else ('Статья расходов','Введите ответ.')))
    elif screen in google_menu.SCREENS:
        if int(cid)<=0:return open_dashboard(cid)
        text,markup=google_menu.view(__import__(__name__),cid,screen)
    elif screen in ('interface','interface_module'):
        text,markup=ui.interface_view(panel,allow_forward=forwarding_owner(cid),allow_mini=int(cid)>0 and bool(mini_app.url(__import__(__name__))))
    elif screen=='keyboard_mode':
        text,markup=ui.keyboard_mode_view(panel.get('keyboard_mode','manual'),panel)
    elif screen=='operation_style':
        text,markup=ui.operation_style_view(panel.get('operation_style',4),panel.get('operation_single_line',0),panel.get('operation_line_width',ui.OP_LINE_WIDTH),panel.get('operation_bold',-1),panel.get('operation_ascending',0),panel.get('summary_after',0),panel.get('operations_one_window',0),panel.get('running_inline_balance',0),panel.get('show_ars',0))
    elif screen in ('timers','timer_item'):
        selection=panel.get('category_id') if screen=='timer_item' else None
        text,markup=ui.timer_settings_view(STORE.timers(cid),selection)
    elif screen=='settings':
        text,markup=ui.settings_view(PEER if int(cid)>0 and system_owner(cid) else None,MEGA if int(cid)>0 and system_owner(cid) else (tenant_mega_view(cid) if int(cid)>0 else None),group=int(cid)<0)
        markup['keyboard'].append([{'text':ui.TIMER_HOME}])
    elif screen=='memory':
        if int(cid)<=0 or not system_owner(cid):return open_dashboard(cid)
        text,markup=render_memory.view(MEGA.transport,cache_counts={"Панели чатов":len(PANEL_UI.states),"Контексты владельцев":len(_TENANT_CONTEXTS),"Сессии Google":len(google_auto.SESSIONS)+len(google_auto.ALL_SESSIONS)+len(google_technical.SESSIONS),"Кэш папок MEGA":len(MEGA.browser_cache)}),ui.keyboard([['🔄 Обновить память'],['⬅️ Настройки','🏠 Сегодня']])
    elif screen=='peer_settings':
        if int(cid)<=0 or not system_owner(cid):return open_dashboard(cid)
        text,markup=ui.peer_settings_view(PEER)
    elif screen in ('mega_home','mega_list'):
        if int(cid)<=0 or not system_owner(cid):return open_dashboard(cid)
        listing=MEGA.browser_files if screen=='mega_list' else None
        text,markup=ui.mega_settings_view(MEGA.critical_status(),listing,
              MEGA.browser_loading,int(panel.get('mega_page') or 0),
              MEGA.browser_dir,MEGA.browser_total)
    elif screen=='peer_interval':
        if int(cid)<=0:return open_dashboard(cid)
        text,markup=ui.peer_interval_view(panel.get('peer_digits') or '',panel.get('peer_unit') or 'сек')
    elif screen=='peer_url':
        if int(cid)<=0:return open_dashboard(cid)
        text,markup=ui.peer_url_view()
    elif screen=='restore':
        state=RESTORE_STATUS.get(cid,{})
        pending_job=RESTORE_PENDING.get(cid)
        text,markup=ui.restore_view(state.get('text',''), bool(pending_job), cid in RESTORE_BUSY,
            selection_required=bool(pending_job and pending_job['scope']=='choose_source'),
            can_restore_all=bool(pending_job and pending_job['scope']=='current' and
                                 len(pending_job['full_preview']['chats'])>1),
            choices=pending_job['sources'] if pending_job and pending_job['needs_source'] else None,
            source_page=pending_job['source_page'] if pending_job else 0)
    elif screen in forwarding_handlers.SCREENS:
        text,markup=forwarding_handlers.render_forward(system_routes(),panel,primary=system_owner(cid)) if forwarding_owner(cid) else ui.help_view()
    elif screen=='help':
        text,markup=ui.help_view()
    elif screen=='add':
        text,markup=ui.operation_prompt()
    else:
        STORE.update_panel(cid,view_screen='day')
        return render(cid,force_keyboard=True,notice=notice,generation=generation,bump=bump,bump_after=bump_after,on_published=on_published)
    if notice and screen not in ('day','day_full'):
        text+='\n\nℹ️ '+escape(notice[:260])
    if markup and 'keyboard' in markup and screen not in ('interface','interface_module'):
        labels={b.get('text') for row in markup['keyboard'] for b in row}
        extra=[{'text':label} for label in (reminders.HOME,) if label not in labels]
        if extra:markup={**markup,'keyboard':markup['keyboard']+[extra]}
    trace=SQL_TRACE.get()
    LOG.info('FAST view screen=%s generation=%s route_ms=%.1f build_ms=%.1f',screen,generation,(started-trace['started'])*1000 if trace else 0,(time.perf_counter()-started)*1000)
    result=panel_write(cid,text,markup,force_keyboard=force_keyboard,generation=generation,bump=bump,on_published=on_published,panel=panel,keyboard_only=keyboard_only)
    if bump_after and screen in ('day','day_full') and panel.get('window_mode','default')=='default':
        store=STORE
        def latest(token):
            try:
                if STORE is not store:return
                current=store.panel(cid)
                rules=chat_rules(cid)
                if current.get('view_screen') not in ('day','day_full') or not rules:return
                if effective_finance_mode(cid,rules) not in ('visible','compact'):return
                if store.currency_view_mode(cid,current.get('currency') or 'ARS',effective_finance_mode(cid,rules)) not in ('visible','compact'):return
                render(cid,generation=token,bump=True)
            except Exception:
                LOG.exception('Finance panel quiet refresh failed chat=%s',cid)
        PANEL_UI.after_quiet(store,cid,generation,FINANCE_PANEL_QUIET_SECONDS,latest)
    return result


def open_dashboard(cid,*,notice='',reset=False,force_keyboard=False,bump_after=False):
    if reset:
        STORE.update_panel(cid,view_date=today(),page=0,view_screen='day')
    else:
        STORE.update_panel(cid,view_screen='day')
    return render(cid,force_keyboard=force_keyboard,notice=notice,bump_after=bump_after)


def set_screen(cid,screen,**changes):
    if screen=='currencies':
        STORE.remember_currency_panel(cid)
    STORE.update_panel(cid,view_screen=screen,**changes)
    if screen in ('forward_sources','forward_targets','forward_confirm','forward_register','forward_owner'):
        STORE.touch_deadline(cid,chat_owner(cid) or cid,'forward')
    elif screen=='reminder':STORE.touch_deadline(cid,chat_owner(cid) or cid,'reminder')
    return render(cid,force_keyboard=True)


def open_articles(cid,*,reset=False,**changes):
    panel=STORE.panel(cid)
    if reset or not (panel.get('report_start') and panel.get('report_end')):
        start,end=_report_week(panel.get('view_date') or today(),0)
        defaults=dict(report_start=start,report_end=end,report_kind='mon',
                      report_category=None,report_page=0,report_min=None,report_max=None)
        defaults.update(changes)
        changes=defaults
    return set_screen(cid,'articles_report',**changes)


def show_category(cid,catid,page=0):
    currency=STORE.panel(cid).get('currency') or 'ARS'
    if not STORE.category(cid,catid,currency):
        return open_articles(cid)
    return set_screen(cid,'category',category_id=catid,category_page=page)


def choose_record(cid,uid,record_uid):
    currency=STORE.panel(cid).get('currency') or 'ARS'
    rec=STORE.transaction_by_uid(cid,record_uid)
    selected_day=STORE.panel(cid).get('view_date') or today()
    if (not rec or rec['currency']!=currency or rec['day_key']!=selected_day):
        return render(cid,notice='Запись не найдена на выбранную дату и в этой валюте.')
    STORE.set_state(cid,uid,'record_selected',record_uid=rec['uid'],
                    record_revision=rec['revision'],state_currency=currency)
    return set_screen(cid,'record_edit')


def toggle_record_selection(cid,uid,record_uid,*,panel=None,expected_revision=None):
    currency=(panel or STORE.panel(cid)).get('currency') or 'ARS'
    try:
        STORE.toggle_bulk_uid(cid,uid,record_uid,currency,expected_revision=expected_revision,day=(panel.get('view_date') or today()) if panel else None)
        return render(cid,force_keyboard=True,keyboard_only=True)
    except ValueError as exc:
        return render(cid,notice=str(exc)[:150])


def confirm_selected_records(cid,uid):
    ids=STORE.bulk_candidates(cid,uid)
    if not ids:return render(cid,notice='Сначала выберите операции кнопками ☑️')
    p=STORE.panel(cid);currency=p.get('currency') or 'ARS'
    preview=STORE.bulk_preview(cid,ids)
    if len(preview)!=len(ids) or any(r['currency']!=currency for r in preview):
        STORE.clear_bulk(cid,uid)
        return render(cid,notice='В списке есть записи другой валюты. Выберите заново.')
    STORE.set_state(cid,uid,'bulk_confirm',state_currency=currency)
    return set_screen(cid,'bulk_confirm')

def delete_input(cid,mid,backup_ok):
    if not DELETE_INPUT_MESSAGES:return
    if REQUIRE_BACKUP_FOR_DELETE and not backup_ok:return
    safe_call('deleteMessage',{'chat_id':cid,'message_id':mid})


def delete_navigation_input(cid,mid):
    # A consumed keyboard command is not a financial record or backup event.
    if mid:deferred_call('deleteMessage',{'chat_id':cid,'message_id':mid})


def backup_chat_enabled():
    # Keep the guard even if an old environment or an isolated test assigns '0'.
    raw=str(BACKUP_CHAT_ID or '').strip()
    return bool(raw and not (raw.lstrip('+-').isdigit() and int(raw)==0))


def archive_remote(cid,mid,day,tx,event_key,business_cid=None):
    # A service-wide Telegram backup chat belongs to the primary owner.
    # Never copy another user's private/group finances there implicitly.
    if not backup_chat_enabled() or not system_owner(chat_owner(cid)):return False
    transactions=tx if isinstance(tx,(list,tuple)) else (tx,)
    for i,part in enumerate(transactions,1):
        key=STORE._part_key(event_key,i)
        data={'v':21,'chat_id':STORE.finance_id(cid) if business_cid is None else business_cid,'message_id':mid,'event_key':key,
              'day':day,'amount_minor':part.amount_minor,'currency':part.currency,
              'note':part.note,'ambiguous':int(part.ambiguous)}
        # Only one small event per Telegram log message, never a database book.
        result=safe_call('sendMessage',{'chat_id':BACKUP_CHAT_ID,
           'text':'#FINANCE21 '+json.dumps(data,ensure_ascii=False,separators=(',',':'))})
        if result is None:return False
    return True


def export_csv(cid):
    return business_export.export_csv(__import__(__name__),cid)


def export_business_archive(cid,uid):
    return business_export.export_business_archive(__import__(__name__),cid,uid)


def consume_category_state(cid,uid,txt):
    s=STORE.state(cid,uid)
    if not s:return False
    action=s['action'];catid=s['category_id']
    try:
        currency=STORE.panel(cid).get('currency') or 'ARS'
        if action in ('category_full_add','category_full_edit'):
            if ':' not in txt:
                # Preserve old two-step addition while offering the modern
                # one-message form "Название: слова" when supplied.
                if action=='category_full_add':
                    new_id=STORE.add_category(cid,txt,currency)
                    STORE.set_state(cid,uid,'new_words',new_id,state_currency=currency)
                    set_screen(cid,'prompt',category_id=new_id)
                    return True
                raise ValueError('Формат: Название: ключ1, ключ2')
            name,keywords=txt.split(':',1)
            new_id=STORE.save_category_details(cid,currency,name,keywords,
                     catid=catid if action=='category_full_edit' else None)
            STORE.clear_state(cid,uid)
            MEGA.mark_dirty()
            show_category(cid,new_id)
            return True
        if action=='new_name':
            new_id=STORE.add_category(cid,txt,currency)
            STORE.set_state(cid,uid,'new_words',new_id)
            set_screen(cid,'prompt',category_id=new_id)
            return True
        if action in {'new_words','edit_words'}:
            STORE.set_keywords(cid,catid,'' if txt.strip()=='-' else txt,currency)
            MEGA.mark_dirty()
            STORE.clear_state(cid,uid)
            show_category(cid,catid)
            return True
        if action=='edit_name':
            STORE.update_category(cid,catid,txt,currency)
            STORE.clear_state(cid,uid)
            show_category(cid,catid)
            return True
    except Exception as exc:
        # No extra error message; render the input prompt again and keep state.
        LOG.info('Invalid category edit: %s',exc)
        text,markup=ui.prompt('Ошибка ввода',str(exc).rstrip('.')+'. Введите новое значение.')
        panel_write(cid,text,markup,force_keyboard=False)
        return True
    STORE.clear_state(cid,uid)
    return True


def _shift_month(ym,delta):
    y,m=map(int,ym.split('-'))
    n=(y*12 + m-1)+delta
    year,month=divmod(n,12)
    month+=1
    if 2000<=year<=2100:return f'{year:04d}-{month:02d}'
    return ym


def _report_week(day,first_weekday):
    anchor=date.fromisoformat(day)
    start=anchor-timedelta(days=(anchor.weekday()-first_weekday)%7)
    return start.isoformat(),(start+timedelta(days=6)).isoformat()


def _selected_ids(text,limit=40):
    if not re.fullmatch(r'[0-9,;\s]+',text.strip()):
        raise ValueError('Ожидаются только номера ID, разделённые пробелом или запятой')
    ids=list(dict.fromkeys(int(x) for x in re.findall(r'\d+',text)))
    if not ids or len(ids)>limit or min(ids)<1:
        raise ValueError(f'Выберите от 1 до {limit} положительных ID')
    return ids


def _reserve_payload(cid,currency,text):
    from finance_parser import parse_amount
    raw=text.strip()
    if re.fullmatch(r'[+-]?\s*\d[\d., ]*',raw):
        amount,ambiguous=parse_amount(raw.lstrip('+-').strip())
        if ambiguous or not amount or amount>2**63-1:raise ValueError('Укажите положительную однозначную сумму')
        return None,amount
    txs=_parse_edit_transaction(raw,currency)
    if len(txs)!=1 or txs[0].currency!=currency or txs[0].ambiguous or not txs[0].amount_minor or abs(txs[0].amount_minor)>2**63-1:
        raise ValueError('Нужна одна положительная однозначная сумма в выбранной валюте')
    name=txs[0].note.strip()
    return name or None,abs(txs[0].amount_minor)


def _reserve_list_payload(text):
    from finance_parser import parse_amount
    items=[]
    for part in re.split(r'[:\n]+',text.strip()):
        part=part.strip()
        if not part:continue
        m=re.search(r'(?<![\w.,])([+-]?(?:\d{1,3}(?:[ .]\d{3})+(?:,\d{1,2})?|\d{1,3}(?:,\d{3})+(?:\.\d{1,2})?|\d+(?:[.,]\d{1,2})?))\s*$',part)
        if not m:raise ValueError('Формат: Имя1 1000 : Имя2 5777')
        amount,ambiguous=parse_amount(m.group(1).lstrip("+-"))
        if ambiguous or not amount:raise ValueError('Укажите однозначную ненулевую сумму')
        items.append((part[:m.start()].strip() or f'Сумма {len(items)+1}',abs(amount)))
    if not 1<=len(items)<=30:raise ValueError('Нужно 1–30 сумм')
    return items


def ledger_source_allowed(cid,source):
    # Shared ledger retains true source keys after switching contours.
    cid,source=int(cid),int(source)
    if cid==source:return True
    return bool(OWNER_ID and STORE.finance_id(cid)==OWNER_ID and
                (source==OWNER_ID or system_routes().was_shared_actor(source)))


def _sync_bulk_finance(cid,rows):
    unique={}
    for r in rows:
        match=re.fullmatch(r'tg:(-?\d+):(\d+)(?::p[2-4])?',r['event_key'])
        if match and ledger_source_allowed(cid,int(match.group(1))):unique[tuple(map(int,match.groups()))]=r['day_key']
    for (source,mid),day in unique.items():
        _schedule_link_change(source,mid,None,day,source_backed=True)
    refresh_shared_peer(cid)


_EDIT_HEADER=re.compile(r'^✏️UID:([A-Za-z0-9:_-]{8,160}?):(\d+)(?::(-?\d+))?\s*\n(.+)$',re.S)

def _edit_body(state,txt):
    """Returns payload when marker matches *this* selected UID and revision.

    Ordinary amounts with no marker are NEVER edited.
    """
    supplied=str(txt or '').strip()
    # Telegram's switch_inline_query_current_chat may prefix @botname.
    supplied=re.sub(r'^@[A-Za-z0-9_]{5,32}\s+', '',supplied,count=1)
    match=_EDIT_HEADER.fullmatch(supplied)
    if not match:return None
    if match.group(1)!=str(state.get('record_uid') or ''):
        raise ValueError('UID изменён. Откройте запись заново.')
    if int(match.group(2))!=int(state.get('record_revision') or 0):
        raise ValueError('Версия записи изменилась. Откройте запись заново.')
    if match.group(3) is not None:
        target=int(state.get('category_id') or state.get('target_chat_id') or 0)
        if target and int(match.group(3))!=target:
            raise ValueError('Чат записи изменён. Откройте запись заново.')
    return match.group(4).strip()

def _parse_edit_transaction(body,currency):
    # The draft inserts a currency token after the amount. It is metadata, not a note.
    raw=str(body or '').strip()
    from finance_business import AMOUNT_TOKEN
    match=re.match(r'^([+−–-]?\s*'+AMOUNT_TOKEN+r')\s+([A-Za-z]{3,8})(?=\s|$)',raw)
    if match and match.group(2).upper()==currency:
        tail=raw[match.end():].strip()
        from finance_parser import parse_amount
        number=match.group(1).strip()
        try:amount,ambiguous=parse_amount(number.lstrip('+−–-').strip())
        except ValueError:return ()
        return (Transaction(amount if number.startswith('+') else -amount,currency,tail,ambiguous),)
    return parse_financial_message(raw,default_currency=currency,allow_legacy=True)

def _consume_direct_uid_edit(cid,uid,txt,mid=None):
    """Reject abandoned templates; require a live edit state, UID and revision."""
    supplied=re.sub(r'^@[A-Za-z0-9_]{5,32}\s+', '',str(txt or '').strip(),count=1)
    match=_EDIT_HEADER.fullmatch(supplied)
    if not match:return False
    try:
        state=STORE.state(cid,uid)
        if not state or state.get('action')!='record_change':raise ValueError('Редактирование отменено. Выберите запись заново.')
        _edit_body(state,txt)
        target_chat=match.group(3)
        if target_chat is not None and int(target_chat)!=int(cid):
            raise ValueError('Сообщение предназначено для другого чата')
        rec=STORE.transaction_by_uid(cid,match.group(1))
        if not rec:
            raise ValueError('Операция не найдена в этом чате')
        if int(rec['revision'])!=int(match.group(2)):
            raise ValueError('Запись уже изменена. Откройте её снова')
        txs=_parse_edit_transaction(match.group(4),rec['currency'])
        if len(txs)!=1 or txs[0].currency!=rec['currency'] or txs[0].ambiguous:
            raise ValueError('Нужна одна однозначная сумма в исходной валюте')
        if not _finance_change(cid,rec,txs[0],expected_revision=rec['revision']):
            raise ValueError('Запись уже изменена')
        STORE.clear_state(cid,uid)
        STORE.update_panel(cid,view_screen='operations')
        render(cid,notice='✅ Запись изменена',on_published=_edit_cleanup(cid,uid,rec,mid))
    except (ValueError,KeyError) as exc:
        render(cid,notice='Ошибка исправления: '+str(exc)[:125])
    return True


def _drop_unmarked_edit(cid,uid,txt):
    """A typed new amount without the draft marker cancels editing immediately.

    Return True only when the old edit state was discarded.
    """
    state=STORE.state(cid,uid)
    if not state or state['action']!='record_change':return False
    if _edit_body_header_present(txt) or _routing_control(txt):return False
    return _cancel_edit(cid,uid,txt)

def _edit_body_header_present(txt):
    supplied=re.sub(r'^@[A-Za-z0-9_]{5,32}\s+', '',str(txt or '').strip(),count=1)
    return supplied.startswith('✏️UID:')

# Cached only for display/deeplink composition, never stored in a finance table.
_BOT_USERNAME_CACHE=None

def _bot_username():
    """Resolve bot public username once; no remote request per finance edit."""
    global _BOT_USERNAME_CACHE
    if _BOT_USERNAME_CACHE:return _BOT_USERNAME_CACHE
    candidate=(os.getenv('BOT_USERNAME') or '').strip().lstrip('@')
    if not candidate:
        try:
            me=TG.call('getMe',timeout=4)
            candidate=str((me or {}).get('username') or '').strip().lstrip('@')
        except Exception as exc:
            LOG.warning('Cannot resolve Telegram bot username for edit draft: %s',type(exc).__name__)
            return ''
    if not re.fullmatch(r'[A-Za-z0-9_]{5,32}',candidate):return ''
    _BOT_USERNAME_CACHE=candidate
    return candidate

# Telegram prompt IDs are persisted in UI preferences, with a local cache.
_EDIT_PROMPTS=render_memory.Cache(512)

def _remove_edit_prompt(cid,uid):
    key=(cid,uid)
    prompt=_EDIT_PROMPTS.pop(key,None)
    mid=STORE.edit_prompt_id(cid,uid) or (prompt[2] if prompt else None)
    STORE.set_edit_prompt_id(cid,uid,None)
    if mid:delete_navigation_input(cid,mid)


def _bulk_continuation(txt):
    # Page navigation preserves selection; a new day or unrelated action does not.
    return (txt in ('◀️ Список записей','Список записей ▶️','✅ Удалить выбранное','❌ Отмена удаления')
            or bool(re.fullmatch(r'🗑 Выбранные \(\d+\)',txt))
            or bool(re.fullmatch(r'(?:✅)?🗑 −?\d.*',txt)))


def _cancel_edit(cid,uid,txt=''):
    state,canceled=STORE.state_for_action(cid,uid,discard_bulk=not _bulk_continuation(txt))
    # Non-menu input and edit prompts do not necessarily redraw the panel.
    # Refresh checkmarks before those actions; ordinary navigation draws its own screen.
    if canceled and (not _routing_control(txt) or txt.startswith('✏️ ') or _edit_body_header_present(txt)) and STORE.panel(cid).get('view_screen')=='operations':
        render(cid)
    if _edit_body_header_present(txt):return False
    if not state or state.get('action') not in ('record_change','remote_record_change'):
        if (cid,uid) in _EDIT_PROMPTS or STORE.edit_prompt_id(cid,uid):_remove_edit_prompt(cid,uid)
        return False
    STORE.clear_state(cid,uid)
    if state['action']=='remote_record_change':
        source=int(state.get('category_id') or 0)
        if source<0:
            old=STORE.state(source,uid)
            if old and old.get('action')=='record_change' and old.get('record_uid')==state.get('record_uid'):
                STORE.clear_state(source,uid);_remove_edit_prompt(source,uid)
                if STORE.panel(source).get('view_screen')=='record_edit':STORE.update_panel(source,view_screen='operations')
    else:
        if int(cid)<0:
            remote=STORE.state(uid,uid)
            if remote and remote.get('action')=='remote_record_change' and int(remote.get('category_id') or 0)==int(cid):STORE.clear_state(uid,uid)
        _remove_edit_prompt(cid,uid)
        if STORE.panel(cid).get('view_screen')=='record_edit':
            if txt in ('✏️ Изменить запись','📅 Изменить дату','📁 Назначить статью','🗑 Удалить запись'):
                STORE.set_state(cid,uid,'record_selected',record_uid=state['record_uid'],record_revision=state['record_revision'],state_currency=state['state_currency'])
            else:STORE.update_panel(cid,view_screen='operations')
    return True


def _edit_cleanup(cid,uid,rec,mid=None,input_chat=None):
    key=(cid,uid)
    prompt=_EDIT_PROMPTS.get(key)
    if prompt and prompt[:2]!=(rec['uid'],rec['revision']):prompt=None
    prompt_id=STORE.edit_prompt_id(cid,uid) or (prompt[2] if prompt else None)
    def cleanup():
        if prompt_id and STORE.edit_prompt_id(cid,uid)==prompt_id:_remove_edit_prompt(cid,uid)
        if mid:delete_navigation_input(cid if input_chat is None else input_chat,mid)
    return cleanup


def _send_edit_template(cid,rec,user_id=None):
    """Telegram-native prefill, matching FinStart's switch_inline_query_current_chat.

    ReplyKeyboard buttons cannot set the composer text. For the lower edition a
    single transient inline INSERT control is the necessary Telegram API
    exception; it does not change the permanent lower keyboard or routing.
    Telegram enters inline mode and prefixes @bot; the user can remove that
    prefix before sending an ordinary message. UID/revision remain authoritative.
    """
    is_group=int(cid)<0
    draft=ui.record_edit_draft(rec,target_chat_id=int(cid) if is_group else None)
    # This Telegram inline-query field has a limit of 256 characters. Never
    # silently truncate original note or UID: that could corrupt financial data.
    if len(draft)>256:
        safe_call('sendMessage',{'chat_id':cid,
            'text':f'⚠️ Запись #{int(rec["id"])} слишком длинная для автоматической вставки '
                   '(ограничение Telegram — 256 символов). Текущая запись не изменена. '
                   'Откройте короткую запись либо введите полный текст с UID вручную.'})
        return
    if user_id is not None:
        _remove_edit_prompt(cid,user_id)
        STORE.set_state(cid,user_id,'record_change',record_uid=rec['uid'],record_revision=rec['revision'],state_currency=rec['currency'])
    # Preserve per-user remote state for group-origin fallback workflows; group
    # inline insertion itself stays in the original chat and uses local state.
    if is_group and user_id is not None:
        STORE.set_state(int(user_id),int(user_id),'remote_record_change',catid=int(cid),
                        record_uid=rec['uid'],record_revision=rec['revision'],
                        state_currency=rec['currency'],timer_key='edit',deadline=STORE.state_deadline(cid,user_id))
    msg='✏️ Измените сумму или описание в открывшемся поле ввода.'
    markup={'inline_keyboard':[[{
        'text':'✏️ Вставить в поле',
        'switch_inline_query_current_chat':draft,
    }]]}
    sent=safe_call('sendMessage',{'chat_id':cid,'text':msg,'parse_mode':'HTML',
                             'reply_markup':markup})
    if isinstance(sent,dict) and sent.get('message_id') and user_id is not None:
        current=STORE.state(cid,user_id) or {}
        if current.get('action')!='record_change' or current.get('record_uid')!=rec['uid'] or current.get('record_revision')!=rec['revision']:
            delete_navigation_input(cid,sent['message_id']);return
        key=(cid,user_id);previous=_EDIT_PROMPTS.get(key)
        _EDIT_PROMPTS[key]=(rec['uid'],rec['revision'],sent['message_id'])
        STORE.set_edit_prompt_id(cid,user_id,sent['message_id'])
        if previous and previous[2]!=sent['message_id']:
            delete_navigation_input(cid,previous[2])
        deadline=STORE.state_deadline(cid,user_id)
        if deadline and isinstance(TG,Telegram) and TG.transport:
            store=STORE;prompt_id=sent['message_id']
            def expire_prompt():
                if STORE is store and store.claim_expired_prompt(cid,user_id,prompt_id,deadline):
                    if _EDIT_PROMPTS.get(key,(None,None,None))[2]==prompt_id:_EDIT_PROMPTS.pop(key,None)
                    delete_navigation_input(cid,prompt_id)
            TG.transport.later(max(0,deadline-time.time()),expire_prompt)

def _consume_remote_edit_from_private(cid,uid,txt,mid=None):
    """Group-origin UID edit completed in the user's own chat via draft link.

    No group finance changes are performed without a matching previously
    selected SQL state AND ownership authorization. A markerless amount cancels
    both edit states and is handled normally as NEW personal finance.
    """
    if int(cid)!=int(uid):return False
    state=STORE.state(cid,uid)
    if not state or state.get('action')!='remote_record_change':return False
    source=int(state.get('category_id') or 0)
    if source>=0 or not source:
        STORE.clear_state(cid,uid)
        return bool(_edit_body_header_present(txt))
    if not _edit_body_header_present(txt):
        _cancel_edit(cid,uid,txt)
        return False
    try:
        if not can_manage(source,uid,'supergroup'):
            raise ValueError('У вас нет прав на финансы исходной группы')
        if _expire_interface(source,uid):raise ValueError('Время редактирования исходной группы истекло')
        original_state=STORE.state(source,uid)
        if not original_state or original_state.get('action')!='record_change' or (
            original_state.get('record_uid')!=state.get('record_uid') or
            int(original_state.get('record_revision') or 0)!=int(state.get('record_revision') or 0)):
            raise ValueError('Редактирование устарело. Выберите запись заново')
        body=_edit_body(state,txt)
        if body is None:raise ValueError('Служебный UID отсутствует')
        rec=STORE.transaction_by_uid(source,state['record_uid'])
        currency=state['state_currency']
        if not rec or rec['currency']!=currency or rec['event_key'].startswith('fwd:'):
            raise ValueError('Исходная финансовая запись недоступна')
        txs=_parse_edit_transaction(body,currency)
        if len(txs)!=1 or txs[0].currency!=currency or txs[0].ambiguous:
            raise ValueError('Нужна одна однозначная сумма исходной валюты')
        if not _finance_change(source,rec,txs[0],expected_revision=state['record_revision']):
            raise ValueError('Запись изменилась. Откройте её заново')
        STORE.clear_state(source,uid)
        STORE.update_panel(source,view_screen='operations')
        render(source,notice='✅ Запись изменена',on_published=_edit_cleanup(source,uid,rec,mid,input_chat=cid))
        safe_call('sendMessage',{'chat_id':cid,'text':'✅ Финансовая запись группы исправлена.'})
    except (ValueError,KeyError) as exc:
        safe_call('sendMessage',{'chat_id':cid,'text':'❌ '+str(exc)[:240]})
    finally:
        STORE.clear_state(cid,uid)
    return True

def consume_finance_state(cid,uid,txt,mid=None):
    state=STORE.state(cid,uid)
    if not state or state['action'] not in {'reserve_add','reserve_edit','reserve_delete','reserve_list',
        'report_dates','report_from','report_to','report_min','report_max','report_category','report_ids',
        'record_change','record_date','reserve_change','currency_add'}:
        return False
    action=state['action']
    if mid and action.startswith('reserve_'):STORE.mark_control_input(cid,mid)
    try:
        p=STORE.panel(cid)
        currency=p.get('currency') or 'ARS'
        day=p.get('view_date') or today()
        if action=='currency_add':
            new_currency=STORE.ensure_currency(cid,txt.strip())
            STORE.clear_state(cid,uid)
            STORE.clear_bulk(cid,uid)
            STORE.switch_currency_panel(cid,new_currency)
            MEGA.mark_dirty()
            return render(cid,force_keyboard=True)
        if action in ('record_change','record_date','reserve_change','reserve_add','reserve_edit','reserve_delete','reserve_list') and state.get('state_currency') and state.get('state_currency')!=currency:
            raise ValueError('Валюта изменилась. Откройте запись заново.')
        if action=='record_date':
            rec=STORE.transaction_by_uid(cid,state.get('record_uid') or '')
            if not rec or rec['currency']!=currency:
                raise ValueError('Запись недоступна')
            parsed_day=date.fromisoformat(txt.strip())
            if not 2000<=parsed_day.year<=2100:raise ValueError('Дата вне допустимого периода')
            tx=Transaction(rec['amount_minor'],currency,rec['note'],bool(rec['ambiguous']))
            if not _finance_change(cid,rec,tx,new_day=parsed_day.isoformat(),
                                   expected_revision=state['record_revision']):
                raise ValueError('Запись не найдена')
            target='operations'
        elif action=='record_change':
            rec=STORE.transaction_by_uid(cid,state.get('record_uid') or '')
            body=_edit_body(state,txt)
            if body is None:raise ValueError('Для исправления нужна служебная строка ✏️UID')
            txs=_parse_edit_transaction(body,currency)
            if not rec or rec['currency']!=currency or len(txs)!=1:
                raise ValueError('Нужна одна сумма в валюте этой записи')
            if txs[0].currency!=currency or txs[0].ambiguous:
                raise ValueError('Нельзя сменить валюту при редактировании. Выберите нужную валюту отдельно.')
            if not _finance_change(cid,rec,txs[0],expected_revision=state['record_revision']):
                raise ValueError('Запись не найдена')
            target='operations'
        elif action=='reserve_change':
            name,amount=_reserve_payload(cid,currency,txt)
            if not STORE.reserve_change(cid,currency,state['category_id'],name,amount):
                raise ValueError('Гомонок не найден')
            target='reserve'
        elif action=='reserve_list':
            if state.get('state_currency')!=currency:raise ValueError('Валюта изменилась. Откройте список заново.')
            STORE.reserve_replace(cid,currency,_reserve_list_payload(txt));target='reserve'
        elif action=='reserve_add':
            name,amount=_reserve_payload(cid,currency,txt)
            STORE.reserve_add(cid,currency,name or 'Без имени',amount)
            target='reserve'
        elif action=='reserve_edit':
            match=re.fullmatch(r'(\d+)\s+(.+)',txt.strip(),re.S)
            if not match:raise ValueError('Нужно: ID сумма название')
            name,amount=_reserve_payload(cid,currency,match.group(2))
            if not STORE.reserve_change(cid,currency,int(match.group(1)),name,amount):
                raise ValueError('Резерв с таким ID не найден')
            target='reserve'
        elif action=='reserve_delete':
            if not re.fullmatch(r'\d+',txt.strip()):raise ValueError('Нужно указать номер резерва')
            if not STORE.reserve_remove(cid,currency,int(txt)):
                raise ValueError('Резерв с таким ID не найден')
            target='reserve'
        elif action=='report_dates':
            match=re.fullmatch(r'(\d{4}-\d{2}-\d{2})\s+(\d{4}-\d{2}-\d{2})',txt.strip())
            if not match:raise ValueError('Формат: ГГГГ-ММ-ДД ГГГГ-ММ-ДД')
            start,end=STORE.validated_period(*match.groups())
            STORE.update_panel(cid,report_start=start,report_end=end,report_kind='custom',report_page=0)
            target='report_filter'
        elif action in ('report_from','report_to'):
            from datetime import datetime as dt
            raw=txt.strip()
            selected=(dt.strptime(raw,'%d.%m.%Y').date() if '.' in raw else date.fromisoformat(raw)).isoformat()
            lo=selected if action=='report_from' else (p.get('report_start') or day)
            hi=selected if action=='report_to' else (p.get('report_end') or day)
            # If selecting a boundary outside current range, move the other boundary too.
            if lo>hi:
                if action=='report_from':hi=lo
                else:lo=hi
            lo,hi=STORE.validated_period(lo,hi)
            STORE.update_panel(cid,report_start=lo,report_end=hi,report_kind='custom',report_page=0)
            target='report_filter'
        elif action in ('report_min','report_max'):
            from decimal import Decimal
            raw=txt.strip().replace(' ','').replace(',','.')
            value=None
            if raw!='-':
                if not re.fullmatch(r'\d{1,13}(?:\.\d{1,2})?',raw):raise ValueError('Введите неотрицательную сумму, до двух знаков после запятой')
                value=int(Decimal(raw)*100)
            lo=value if action=='report_min' else p.get('report_min')
            hi=value if action=='report_max' else p.get('report_max')
            if lo is not None and hi is not None and lo>hi:raise ValueError('Нижняя граница больше верхней')
            STORE.update_panel(cid,**{action:value,'report_page':0})
            target='report_filter'
        elif action=='report_category':
            STORE.clear_state(cid,uid)
            set_screen(cid,'report_category_picker',category_list_page=0)
            return True
        elif action=='report_ids':
            ids=_selected_ids(txt,100)
            STORE.report_ids(cid,uid,ids)
            STORE.update_panel(cid,report_kind='ids',report_page=0)
            target='articles_report'
        STORE.clear_state(cid,uid)
        if action in ('reserve_add','reserve_edit','reserve_delete','reserve_change','reserve_list'):
            MEGA.mark_dirty()
        if action=='record_change':
            STORE.update_panel(cid,view_screen=target)
            render(cid,force_keyboard=True,on_published=_edit_cleanup(cid,uid,rec,mid))
        else:set_screen(cid,target)
    except Exception as exc:
        text,markup=ui.prompt('Ошибка',str(exc)[:200]+'. Повторите ввод или отмените.')
        panel_write(cid,text,markup,force_keyboard=False)
    return True

def consume_peer_state(cid,uid,txt):
    if int(cid)!=int(uid):return False
    state=STORE.state(cid,uid)
    if not state or state['action']!='peer_url':return False
    try:
        url=clean_url('' if txt.strip()=='-' else txt.strip())
        if not system_private(cid,uid):return False
        PEER.configure('peer_url',url)
        MEGA.mark_dirty()
        STORE.clear_state(cid,uid)
        set_screen(cid,'peer_settings')
    except ValueError as exc:
        text,markup=ui.prompt('Недопустимый адрес',str(exc))
        panel_write(cid,text,markup,force_keyboard=False)
    return True


# A tiny time filter for UI commands only. No global button lock, no sleeping;
# finance events and different chat/user pairs are never serialized.
_MENU_LAST={}

def _menu_button_debounced(cid,uid,label,callback=False):
    key=(int(cid),int(uid),'callback' if callback else 'reply')
    now=time.monotonic()
    prior=_MENU_LAST.get(key)
    if prior:
        last_t,last_text=prior
        if now-last_t<(1.2 if label==last_text else 0.25):
            return True
    _MENU_LAST[key]=(now,label)
    if len(_MENU_LAST)>4096:
        # Infrequent maintenance, not on the normal finance path.
        _MENU_LAST.clear()
        _MENU_LAST[key]=(now,label)
    return False


def _refresh_mega_browser(cid, force=False):
    if MEGA.browser_loading:return
    MEGA.browser_loading=True
    def work():
        try:
            MEGA.list_remote_files(force=force)
            notice='✅ Список MEGA обновлён' if force else ''
        except Exception as exc:
            label = str(exc) if isinstance(exc, MegaUploadError) else type(exc).__name__
            notice='❌ Список MEGA недоступен (' + label[:85] + ')'
            LOG.warning('MEGA browser list failed (%s)', label)
        finally:
            MEGA.browser_loading=False
        try:
            if system_private(cid,cid) and STORE.panel(cid).get('view_screen')=='mega_list':
                render(cid,force_keyboard=True,notice=notice)
        except Exception:LOG.exception('MEGA listing UI error')
    threading.Thread(target=work,daemon=True,name='mini-mega-list').start()


def _download_mega_browser(cid,index):
    # Capture selection in the webhook thread. Refreshes must not change the
    # chosen file before the worker begins.
    try:
        item = MEGA.select_browser_file(index)
    except MegaUploadError as exc:
        render(cid,notice='❌ Не удалось выбрать файл: '+str(exc)[:90])
        return
    def work():
        with tempfile.TemporaryDirectory(prefix='finance_mega_send_') as tmp:
            path = Path(tmp) / 'selected_download'
            try:
                MEGA.download_remote_file(item,path)
            except MegaUploadError as exc:
                LOG.warning('MEGA fetch for Telegram failed (%s)',str(exc))
                safe_call('sendMessage',{'chat_id':cid,'text':
                    '❌ MEGA: файл не скачан (' + str(exc)[:90] + '). '
                    'Повторите попытку или обновите список MEGA.'})
                return
            except Exception as exc:
                LOG.warning('MEGA fetch for Telegram failed (%s)',type(exc).__name__)
                safe_call('sendMessage',{'chat_id':cid,'text':
                    '❌ MEGA: ошибка скачивания ('+type(exc).__name__+').'})
                return
            filename=item['name']
            if not system_private(cid,cid):return # access may have been revoked during download
            try:
                TG.send_document_from_path(cid, filename, path, timeout=90)
            except TelegramError as exc:
                LOG.warning('MEGA Telegram delivery failed (%s)',
                            'TELEGRAM_NETWORK_OR_TIMEOUT' if 'NETWORK' in str(exc) else 'TELEGRAM_API_ERROR')
                safe_call('sendMessage',{'chat_id':cid,'text':
                    '❌ Файл получен с MEGA, но Telegram не принял его ('+
                    ('тайм-аут сети' if 'NETWORK' in str(exc) else 'ошибка Telegram API')+
                    '). Попробуйте ещё раз.'})
            except Exception as exc:
                LOG.warning('MEGA Telegram delivery failed (%s)',type(exc).__name__)
                safe_call('sendMessage',{'chat_id':cid,'text':
                    '❌ Файл получен с MEGA, но отправка в Telegram не завершена.'})
    threading.Thread(target=work,daemon=True,name='mini-mega-download').start()

def _timer_menu(cid,uid,txt,chat_type=None):
    match=re.fullmatch(r'⏱ (\d+)\. .+',txt)
    seconds=re.fullmatch(r'⏱ (\d+) сек',txt)
    if txt=='⏱ Проверить сервер':
        if not can_manage(cid,uid,chat_type or ('group' if cid<0 else 'private')):return True
        if STORE.panel(cid).get('view_screen') not in ('timers','timer_item'):return True
        try:
            if not reminders.configured():raise RuntimeError('Сервер напоминаний не настроен')
            token=fast_engine.TIMEOUT_CONTEXT.set((cid,STORE.timers(cid)))
            try:status=reminders.ping_once()
            finally:fast_engine.TIMEOUT_CONTEXT.reset(token)
            render(cid,notice='Сервер: HTTP '+str(status.get('http')))
        except Exception as exc:render(cid,notice='Проверка сервера не удалась: '+type(exc).__name__)
        return True
    if txt==ui.TIMER_HOME or match or seconds:
        if not can_manage(cid,uid,chat_type or ('group' if cid<0 else 'private')):return True
        panel=STORE.panel(cid)
        if txt==ui.TIMER_HOME:STORE.clear_state(cid,uid);set_screen(cid,'timers');return True
        if match and panel['view_screen']=='timers':
            index=int(match.group(1))-1
            if 0<=index<len(fast_engine.TIMER_SPECS):set_screen(cid,'timer_item',category_id=index)
            return True
        if seconds and panel['view_screen']=='timer_item':
            try:STORE.set_timer(cid,list(fast_engine.TIMER_SPECS)[panel['category_id']],int(seconds.group(1)));MEGA.mark_dirty();render(cid)
            except (ValueError,IndexError,TypeError) as exc:render(cid,notice=str(exc))
            return True
        return True
    return False


def _expire_interface(cid,uid,txt='',callback=False):
    expired,due=STORE.expire_ui(cid,uid)
    if not expired and not due:return False
    p=STORE.panel(cid);screen=p.get('view_screen')
    if expired and expired['action'] in ('record_change','remote_record_change'):
        _remove_edit_prompt(cid,uid)
        if expired['action']=='remote_record_change':
            # Never delete a newer source state from a different edit session.
            source=expired.get('category_id')
            if source and source<0:
                old,_=STORE.expire_ui(source,uid)
                if old and old['action']=='record_change':_remove_edit_prompt(source,uid)
    if screen in ('operations','bulk_confirm','record_edit','record_delete_confirm','assign_category'):
        STORE.update_panel(cid,view_screen='operations')
    elif screen in ('fin_prompt','category_sort','category_edit','category_input','reserve_item','reserve_delete') or expired:
        STORE.update_panel(cid,view_screen='day')
    if ('forward' in due and screen in forwarding_handlers.SCREENS) or ('reminder' in due and screen=='reminder'):
        STORE.update_panel(cid,view_screen='day')
    # Old confirmation or late answer is consumed, never reinterpreted as a financial operation.
    render(cid,notice='Время действия истекло. Выберите действие заново.')
    return bool(expired or callback or screen=='bulk_confirm' or ('forward' in due) or ('reminder' in due) or _routing_control(txt))


def handle_menu(cid,uid,txt,reply=None,chat_type=None,*,already_canceled=False):
    """Only exact visible keyboard captions are commands, never callback_data."""
    if _switch_owner_scope(cid,uid,txt):return True
    if _timer_menu(cid,uid,txt,chat_type):return True
    if not already_canceled and _routing_control(txt):_cancel_edit(cid,uid,txt)
    if google_menu.handle(__import__(__name__),cid,uid,txt):return True
    current=STORE.panel(cid) if txt in ui.INTERFACE_CONTROLS or txt in ui.KEYBOARD_CONTROLS else None
    if txt in ui.WORDS_SWITCH or txt in ui.INLINE_DAYS_SWITCH:
        if not can_manage(cid,uid,chat_type or ('group' if int(cid)<0 else 'private')):return True
        if current.get('view_screen') in ('interface_module','keyboard_mode'):
            if txt in ui.WORDS_SWITCH:STORE.set_operation_display(cid,'spiritual_words',int(ui.WORDS_SWITCH[txt]))
            elif current.get('interface_module')=='finance':STORE.set_interface(cid,'inline_days',int(ui.INLINE_DAYS_SWITCH[txt]),'finance')
            MEGA.mark_dirty();render(cid)
        return True
    if txt in ui.INTERFACE_CONTROLS or (current and current.get('view_screen')=='interface_module' and txt in ui.KEYBOARD_CONTROLS):
        if not can_manage(cid,uid,chat_type or ('group' if int(cid)<0 else 'private')):return True
        label=txt.removeprefix('✅ ');screen=current.get('view_screen')
        if txt==ui.INTERFACE_HOME:
            STORE.clear_state(cid,uid);set_screen(cid,'interface');return True
        if label in ui.INTERFACE_MODULES and screen=='interface':
            module=ui.INTERFACE_MODULES[label]
            if module!='forward' or forwarding_owner(cid):
                STORE.set_interface_target(cid,module);set_screen(cid,'interface_module')
            return True
        if screen=='interface_module':
            if label==mini_app.LABEL:
                if int(cid)>0 and current['interface_module']=='finance' and mini_app.url(__import__(__name__)):
                    STORE.set_interface(cid,'interface_mode','mini','finance');MEGA.mark_dirty()
            elif label in ui.INTERFACE_MODES:STORE.set_interface(cid,'interface_mode',ui.INTERFACE_MODES[label],current['interface_module'])
            elif label in ui.WINDOW_MODES:STORE.set_interface(cid,'window_mode',ui.WINDOW_MODES[label],current['interface_module'])
            elif label in ui.KEYBOARD_MODES:STORE.set_interface(cid,'keyboard_mode',ui.KEYBOARD_MODES[label],current['interface_module'])
            STORE.clear_state(cid,uid);set_screen(cid,'interface_module')
        return True
    if txt in ui.KEYBOARD_CONTROLS:
        if not can_manage(cid,uid,chat_type or ('group' if int(cid)<0 else 'private')):return True
        if txt==ui.KEYBOARD_HOME:
            STORE.set_interface_target(cid,current['interface_module'])
            STORE.clear_state(cid,uid);set_screen(cid,'keyboard_mode')
        elif STORE.panel(cid).get('view_screen')=='keyboard_mode':
            STORE.set_keyboard_mode(cid,ui.KEYBOARD_MODES[txt.removeprefix('✅ ')])
            set_screen(cid,'keyboard_mode')
        return True
    if txt in ui.OP_STYLE_CONTROLS:
        if not can_manage(cid,uid,chat_type or ('group' if int(cid)<0 else 'private')):return True
        if txt==ui.OP_STYLE_HOME:
            STORE.clear_state(cid,uid)
            set_screen(cid,'operation_style')
        elif STORE.panel(cid).get('view_screen')=='operation_style':
            if txt in (ui.OP_SINGLE_ON,ui.OP_SINGLE_OFF):
                set_screen(cid,'operation_style',operation_single_line=int(txt==ui.OP_SINGLE_OFF))
            elif txt in (ui.OP_BOLD_ON,ui.OP_BOLD_OFF):
                set_screen(cid,'operation_style',operation_bold=int(txt==ui.OP_BOLD_OFF))
            elif txt in ui.OP_ORDER_COMMANDS:
                set_screen(cid,'operation_style',operation_ascending=ui.OP_ORDER_COMMANDS[txt],operation_page=0,report_page=0,running_page=0,category_page=0,page=0)
            elif txt in ui.OP_SUMMARY_COMMANDS:
                set_screen(cid,'operation_style',summary_after=ui.OP_SUMMARY_COMMANDS[txt])
                MEGA.mark_dirty()
            elif txt in ui.ARS_SWITCH:
                STORE.set_operation_display(cid,'show_ars',int(ui.ARS_SWITCH[txt]))
                MEGA.mark_dirty()
                set_screen(cid,'operation_style')
            elif txt in ui.OP_WINDOW_COMMANDS or txt in ui.OP_BALANCE_COMMANDS:
                name,value=('operations_one_window',ui.OP_WINDOW_COMMANDS[txt]) if txt in ui.OP_WINDOW_COMMANDS else ('running_inline_balance',ui.OP_BALANCE_COMMANDS[txt])
                STORE.set_operation_display(cid,name,value)
                set_screen(cid,'operation_style',operation_page=0,report_page=0,running_page=0,category_page=0)
            elif txt in ui.OP_WIDTH_BUTTONS:
                panel=STORE.panel(cid)
                if panel.get('operation_single_line') and ui.OP_WIDTH_BUTTONS[txt]==ui.operation_line_width(panel.get('operation_line_width')):
                    set_screen(cid,'operation_style',operation_line_width=ui.next_operation_line_width(panel.get('operation_line_width')))
            else:
                choice=ui.OP_STYLE_BUTTONS[txt.removeprefix('✅ ')]
                set_screen(cid,'operation_style',operation_style=choice)
        return True
    if int(cid)<0 and txt in ('⚙️ Настройки','⬅️ Настройки'):
        if can_manage(cid,uid,chat_type or 'group'):
            STORE.clear_state(cid,uid);set_screen(cid,'settings')
        return True
    # Server settings are only accessible in the owner's private chat.
    if int(cid)==int(uid) and int(cid)>0:
        if system_owner(uid):
            if txt=='🧠 Память' or (txt=='🔄 Обновить память' and STORE.panel(cid).get('view_screen')=='memory'):
                STORE.clear_state(cid,uid)
                set_screen(cid,'memory')
                return True
            if txt=='🌐 Второй сервер':
                set_screen(cid,'peer_settings')
                return True
            if txt=='☁️ MEGA':
                set_screen(cid,'mega_home')
                return True
            if txt=='📂 Файлы MEGA':
                MEGA.browser_dir=''
                MEGA.browser_files=[]
                set_screen(cid,'mega_list',mega_page=0)
                _refresh_mega_browser(cid)
                return True
            if txt=='🔃 Список MEGA' and STORE.panel(cid).get('view_screen')=='mega_list':
                _refresh_mega_browser(cid,force=True)
                render(cid,notice='⏳ Обновляю список непосредственно из MEGA')
                return True
            if txt=='🔄 Обновить MEGA':
                if mini_recovery.request_snapshot(__import__(__name__)) in ('queued','waiting_connection'):
                    render(cid,notice='⏳ Запрошен новый полный снимок всех построчных SQLite. Результат появится после реальной загрузки.')
                else:
                    reason=MEGA.critical_status().get('setup_problem') or 'MEGA_NOT_CONNECTED'
                    render(cid,notice='❌ Снимок не отправлен: '+str(reason))
                return True
            if txt=='⬆️ MEGA' and STORE.panel(cid).get('view_screen')=='mega_list':
                if not MEGA.browser_loading:
                    MEGA.up_browser_folder()
                    set_screen(cid,'mega_list',mega_page=0)
                    _refresh_mega_browser(cid)
                return True
            match=re.fullmatch(r'📁 MEGA (\d+) · .{1,40}',txt)
            if match and STORE.panel(cid).get('view_screen')=='mega_list':
                pos=int(match.group(1))-1
                if 0<=pos<len(MEGA.browser_files) and not MEGA.browser_loading:
                    MEGA.enter_browser_folder(MEGA.browser_files[pos])
                    set_screen(cid,'mega_list',mega_page=0)
                    _refresh_mega_browser(cid)
                return True
            if txt in ('◀️ MEGA','MEGA ▶️') and STORE.panel(cid).get('view_screen')=='mega_list':
                panel=STORE.panel(cid)
                delta=-1 if txt=='◀️ MEGA' else 1
                set_screen(cid,'mega_list',mega_page=max(0,int(panel.get('mega_page') or 0)+delta))
                return True
            match=re.fullmatch(r'📥 MEGA (\d+) · .{1,40}',txt)
            if match and STORE.panel(cid).get('view_screen')=='mega_list':
                _download_mega_browser(cid,int(match.group(1))-1)
                render(cid,notice='⏳ Готовлю файл для отправки через Telegram')
                return True
            if txt=='📸 Снимок сейчас':
                ok=mini_recovery.request_snapshot(__import__(__name__)) in ('queued','waiting_connection')
                render(cid,notice=('⏳ Запрос снимка принят. Ожидается подтверждение загрузки MEGA.' if ok else
                                   '❌ MEGA отключена или ещё не подключена; отправки не было.'))
                return True
        if system_owner(uid) and txt=='⬅️ Второй сервер':
            STORE.clear_state(cid,uid)
            set_screen(cid,'peer_settings')
            return True
        if txt in ('⚙️ Настройки','⬅️ Настройки'):
            STORE.clear_state(cid,uid)
            set_screen(cid,'settings')
            return True
        if not system_owner(uid):
            panel_for_peer=None
        else:
            panel_for_peer=STORE.panel(cid) if txt in (
            '🌐 Адрес сервера','⏱ Интервал','📡 Проверить связь',
            '🔔 Пинг: Вкл','🔔 Пинг: Выкл',*ui.PEER_SWITCH,*ui.choice_commands(ui.PEER_UNITS),
            '✅ Сохранить интервал','⌫','🧹 Сброс','⏱ Сек','⏱ Мин','⏱ Час',
            '0','1','2','3','4','5','6','7','8','9') else None
        if system_owner(uid) and txt=='🌐 Адрес сервера':
            STORE.set_state(cid,uid,'peer_url')
            set_screen(cid,'peer_url')
            return True
        if system_owner(uid) and txt=='⏱ Интервал':
            set_screen(cid,'peer_interval',peer_digits='',peer_unit='сек')
            return True
        if system_owner(uid) and (txt in ui.PEER_SWITCH or txt in ('🔔 Пинг: Вкл','🔔 Пинг: Выкл')):
            if not panel_for_peer or panel_for_peer.get('view_screen')!='peer_settings':return True
            desired=ui.PEER_SWITCH.get(txt,txt.endswith('Вкл'))
            PEER.configure('peer_enabled','1' if desired else '0')
            if desired:PEER.start()
            MEGA.mark_dirty()
            set_screen(cid,'peer_settings')
            return True
        if system_owner(uid) and txt=='📡 Проверить связь':
            def check_peer():
                try:ok,reason=PEER.ping_once()
                except Exception:ok,reason=False,'INVALID_URL'
                render(cid,notice=('✅ Связь с сервером есть' if ok else '❌ Нет ответа: '+reason))
            threading.Thread(target=check_peer,daemon=True,name='peer-ping-now').start()
            render(cid,notice='Проверка связи запущена в отдельном потоке')
            return True
        if panel_for_peer and panel_for_peer.get('view_screen')=='peer_interval':
            if txt in '0123456789' and len(txt)==1:
                digits=str(panel_for_peer.get('peer_digits') or '')
                if len(digits)<5:
                    STORE.update_panel(cid,peer_digits=(digits+txt).lstrip('0') or '0')
                render(cid,force_keyboard=True)
                return True
            if txt=='⌫':
                STORE.update_panel(cid,peer_digits=str(panel_for_peer.get('peer_digits') or '')[:-1])
                render(cid,force_keyboard=True)
                return True
            if txt=='🧹 Сброс':
                STORE.update_panel(cid,peer_digits='')
                render(cid,force_keyboard=True)
                return True
            units={**ui.choice_commands(ui.PEER_UNITS),'⏱ Сек':'сек','⏱ Мин':'мин','⏱ Час':'час'}
            if txt in units:
                STORE.update_panel(cid,peer_unit=units[txt])
                render(cid,force_keyboard=True)
                return True
            if txt=='✅ Сохранить интервал':
                value=int(panel_for_peer.get('peer_digits') or '0') * {
                    'сек':1,'мин':60,'час':3600}.get(panel_for_peer.get('peer_unit'),1)
                if not 1<=value<=86400:
                    render(cid,notice='Нужно выбрать интервал 1–86400 секунд')
                else:
                    PEER.configure('peer_interval_seconds',str(value))
                    MEGA.mark_dirty()
                    set_screen(cid,'peer_settings')
                return True
    if restore_menu_action(cid,uid,txt,reply,chat_type):return True
    p=STORE.panel(cid)
    screen=p.get('view_screen') or 'day'
    day=p.get('view_date') or today()
    if txt=='📋 Полное окно':
        set_screen(cid,'day_full')
        return True
    if txt=='⚙️ Финансы валюты':
        STORE.clear_state(cid,uid)
        set_screen(cid,'currency_mode')
        return True
    if screen=='currency_mode':
        modes={**ui.choice_commands(ui.CURRENCY_CHOICES),'✅ Полное окно':'visible','🧮 Краткий баланс':'compact',
               '🔕 Без окна':'silent','🌐 Общий режим':'inherit'}
        if txt in modes:
            STORE.set_currency_view_mode(cid,p.get('currency') or 'ARS',modes[txt])
            MEGA.mark_dirty()
            render(cid,force_keyboard=True)
            return True
    if screen=='currencies' and txt=='🗑 Убрать валюту с окна':
        STORE.clear_state(cid,uid);set_screen(cid,'currency_remove',currency_page=0);return True
    if screen=='currency_remove':
        if txt in ('◀️ Убрать валюты','Убрать валюты ▶️'):
            set_screen(cid,'currency_remove',currency_page=max(0,(p.get('currency_page') or 0)+(1 if txt.endswith('▶️') else -1)));return True
        m=re.fullmatch(r'🗑 Валюта ([A-Z]{3,10})',txt)
        if m:
            code=m.group(1)
            try:
                changed=STORE.remove_unused_currency(cid,code)
                if changed:
                    if (p.get('currency') or 'ARS')==code:
                        STORE.ensure_currency(cid,'ARS');STORE.switch_currency_panel(cid,'ARS');STORE.update_panel(cid,view_screen='currency_remove',currency_page=0)
                    MEGA.mark_dirty()
                render(cid,force_keyboard=True,notice='Валюта убрана с окна.' if changed else 'Валюта уже убрана.')
            except ValueError as exc:render(cid,notice=str(exc))
            return True
    if screen=='currencies' and txt=='➕ Другая валюта':
        STORE.set_state(cid,uid,'currency_add')
        set_screen(cid,'fin_prompt')
        return True
    if txt=='🧳 Гомонок':
        STORE.clear_state(cid,uid)
        set_screen(cid,'reserve')
        return True
    if txt in ('📚 Расходы по статьям','📁 Статьи'):
        STORE.clear_state(cid,uid)
        open_articles(cid,reset=True)
        return True
    if txt=='🧮 После каждой операции':
        STORE.clear_state(cid,uid)
        set_screen(cid,'running',running_page=0)
        return True
    if txt=='📭 За сегодня нет расходов':
        render(cid,notice='Нет записей на сегодня.')
        return True
    if txt=='✏️ Операции':
        STORE.clear_state(cid,uid)
        set_screen(cid,'operations',operation_page=0)
        return True
    currency=p.get('currency') or 'ARS'
    if txt=='⬅️ К операциям':
        STORE.clear_state(cid,uid)
        set_screen(cid,'operations')
        return True
    if txt=='⬅️ К Гомонку':
        STORE.clear_state(cid,uid)
        set_screen(cid,'reserve')
        return True
    if screen in ('record_edit','record_delete_confirm','assign_category'):
        state=STORE.state(cid,uid) or {}
        rec=STORE.transaction_by_uid(cid,state.get('record_uid') or '')
        if txt=='❌ Отмена':
            STORE.clear_state(cid,uid);set_screen(cid,'operations');return True
        if not rec or rec['currency']!=currency:
            STORE.clear_state(cid,uid);set_screen(cid,'operations');return True
        if screen=='record_edit':
            if txt=='✏️ Изменить запись':
                STORE.set_state(cid,uid,'record_change',record_uid=rec['uid'],
                       record_revision=rec['revision'],state_currency=currency)
                _send_edit_template(cid,rec,user_id=uid)
                return True
            if txt=='📅 Изменить дату':
                STORE.set_state(cid,uid,'record_date',record_uid=rec['uid'],
                       record_revision=rec['revision'],state_currency=currency)
                set_screen(cid,'fin_prompt');return True
            if txt=='🗑 Удалить запись':
                STORE.set_state(cid,uid,'record_selected',record_uid=rec['uid'],
                       record_revision=rec['revision'],state_currency=currency,timer_key='single_confirm')
                set_screen(cid,'record_delete_confirm');return True
            if txt=='📁 Назначить статью':
                if rec['amount_minor']>=0:
                    render(cid,notice='Статьи назначаются только расходам.');return True
                STORE.set_state(cid,uid,'record_selected',record_uid=rec['uid'],record_revision=rec['revision'],state_currency=currency,timer_key='category')
                set_screen(cid,'assign_category');return True
        if screen=='record_delete_confirm' and txt=='✅ Удалить запись':
            try:
                if not _finance_change(cid,rec,delete=True,expected_revision=state['record_revision']):
                    raise ValueError('Запись не найдена')
                STORE.clear_state(cid,uid)
                return set_screen(cid,'operations')
            except ValueError as exc:
                render(cid,notice=str(exc)[:150]);return True
        if screen=='assign_category':
            match=re.fullmatch(r'📁 #(\d+) · .+',txt)
            if match or txt=='📁 Без статьи':
                catid=int(match.group(1)) if match else None
                try:
                    STORE.assign_category(cid,rec['uid'],currency,catid)
                    MEGA.mark_dirty()
                    STORE.clear_state(cid,uid)
                    return set_screen(cid,'operations')
                except ValueError as exc:
                    render(cid,notice=str(exc)[:150]);return True
    if screen=='reserve_item':
        state=STORE.state(cid,uid) or {}
        if txt=='❌ Отмена':
            STORE.clear_state(cid,uid);set_screen(cid,'reserve');return True
        item=STORE.reserve_one(cid,currency,state.get('category_id') or 0)
        if not item:
            STORE.clear_state(cid,uid);set_screen(cid,'reserve');return True
        if txt=='✏️ Изменить резерв':
            STORE.set_state(cid,uid,'reserve_change',catid=item['id'],state_currency=currency)
            set_screen(cid,'fin_prompt');return True
        if txt=='🗑 Удалить резерв':
            set_screen(cid,'reserve_delete_confirm');return True
    if screen=='reserve_delete_confirm':
        if txt=='❌ Отмена':return set_screen(cid,'reserve')
        if txt=='✅ Удалить резерв':
            state=STORE.state(cid,uid) or {}
            if state.get('state_currency')==currency:
                STORE.reserve_remove(cid,currency,state.get('category_id') or 0)
                MEGA.mark_dirty()
            STORE.clear_state(cid,uid)
            set_screen(cid,'reserve');return True
    if screen=='reserve':
        m=re.fullmatch(r'🧳 #(\d+) · .*',txt)
        if m:
            rid=int(m.group(1))
            if STORE.reserve_one(cid,currency,rid):
                STORE.set_state(cid,uid,'reserve_selected',catid=rid,state_currency=currency)
                set_screen(cid,'reserve_item')
            return True
        if txt in ('◀️ Резервы','Резервы ▶️'):
            step=-1 if txt.startswith('Резервы') else -1
            if txt.endswith('▶️'):step=1
            set_screen(cid,'reserve',reserve_page=max(0,(p.get('reserve_page') or 0)+step))
            return True
        if txt in ('✅ Включено','⬜ Выключено'):
            currency=p.get('currency') or 'ARS'
            STORE.set_reserve_enabled(cid,currency,txt=='⬜ Выключено')
            MEGA.mark_dirty()
            render(cid,force_keyboard=True)
            return True
        if txt=='📝 Задать гомонковые списком':
            STORE.set_state(cid,uid,'reserve_list',state_currency=currency);set_screen(cid,'fin_prompt');return True
        choices={'➕ Добавить резерв':'reserve_add','✏️ Изменить резерв':'reserve_edit',
                 '🗑 Удалить резерв':'reserve_delete'}
        if txt in choices:
            STORE.set_state(cid,uid,choices[txt],state_currency=currency);set_screen(cid,'fin_prompt');return True
    if screen=='report_filter':
        if txt in ('📅 Сегодня','📅 Последние 7 дней','📅 Последние 30 дней','📅 Текущий месяц'):
            anchor=date.fromisoformat(today());hi=anchor.isoformat()
            lo=(anchor-timedelta(days={'📅 Сегодня':0,'📅 Последние 7 дней':6,'📅 Последние 30 дней':29}.get(txt,0))).isoformat()
            if txt=='📅 Текущий месяц':lo=hi[:7]+'-01'
            set_screen(cid,'report_filter',report_start=lo,report_end=hi,report_kind='custom',report_page=0);return True
        actions={'📅 С даты':'report_from','📅 По дату':'report_to','📅 Ввести обе даты':'report_dates','💰 От суммы':'report_min','💰 До суммы':'report_max'}
        if txt in actions:
            STORE.set_state(cid,uid,actions[txt]);set_screen(cid,'fin_prompt');return True
        if txt=='💰 Снять ограничения сумм':
            set_screen(cid,'report_filter',report_min=None,report_max=None,report_page=0);return True
        if txt=='✅ Показать расходы':
            STORE.clear_state(cid,uid);set_screen(cid,'articles_report',report_kind='custom',report_page=0);return True
    if screen=='articles_report':
        if txt in ('📆 Неделя Пн–Вс','📆 Неделя Чт–Ср'):
            first=0 if txt=='📆 Неделя Пн–Вс' else 3
            st,en=_report_week(day,first)
            set_screen(cid,'articles_report',report_start=st,report_end=en,
                       report_kind='mon' if first==0 else 'thu',report_page=0)
            return True
        if txt=='📊 Этот месяц':
            st=day[:7]+'-01'
            end=(date.fromisoformat(STORE._next_month(day[:7])+'-01')-timedelta(days=1)).isoformat()
            set_screen(cid,'articles_report',report_start=st,report_end=end,report_kind='month',report_page=0)
            return True
        if txt=='🔎 Фильтр статьи':
            STORE.clear_state(cid,uid)
            set_screen(cid,'report_category_picker',category_list_page=0)
            return True
        if txt=='📁 Без статьи':
            open_articles(cid,report_category=0,report_page=0);return True
        if txt in ('✏️ Настроить статью','📁 Открыть без статьи'):
            catid=p.get('report_category')
            if catid is not None and STORE.category(cid,catid,currency):show_category(cid,catid)
            else:set_screen(cid,'report_category_picker',category_list_page=0)
            return True
        if txt=='🔄 Применить статьи':
            changed=STORE.reapply_categories(cid,currency)
            if changed:MEGA.mark_dirty()
            render(cid,notice=f'Статьи обновлены: {changed} операций.',force_keyboard=True)
            return True
        if txt in ('📅 Свой период','💰 Диапазон сумм'):
            STORE.clear_state(cid,uid);set_screen(cid,'report_filter');return True
        if txt=='📌 Внутренний ID':
            STORE.set_state(cid,uid,'report_ids');set_screen(cid,'fin_prompt');return True
        if txt=='🧹 Очистить фильтр':
            STORE.report_ids(cid,uid,[])
            set_screen(cid,'articles_report',report_category=None,report_kind='custom',report_page=0,report_min=None,report_max=None)
            return True
        if txt in ('◀️ Отчёт','Отчёт ▶️'):
            step=1 if txt.endswith('▶️') else -1
            set_screen(cid,'articles_report',report_page=max(0,(p.get('report_page') or 0)+step))
            return True
    if screen!='report_category_picker' and (txt.startswith('📁 Фильтр · ') or txt in ('📁 Все расходы','◀️ Фильтр статей','Фильтр статей ▶️')):
        # A stale reply-keyboard button must not become a finance amount.
        return True
    if screen=='report_category_picker':
        if txt in ('📁 Все расходы','⬅️ К статьям'):
            changes=dict(report_category=None,report_page=0) if txt=='📁 Все расходы' else {}
            open_articles(cid,**changes)
            return True
        if txt in ('◀️ Фильтр статей','Фильтр статей ▶️'):
            last=max(0,(len(STORE.categories(cid,currency))-1)//8)
            step=1 if txt.endswith('▶️') else -1
            set_screen(cid,'report_category_picker',category_list_page=max(0,min(last,(p.get('category_list_page') or 0)+step)))
            return True
        if txt.startswith('📁 Фильтр · '):
            if txt=='📁 Фильтр · Без статьи':
                open_articles(cid,report_category=0,report_page=0);return True
            cat=next((c for c in STORE.categories(cid,currency) if ui.category_filter_label(c)==txt),None)
            if cat:open_articles(cid,report_category=cat['id'],report_page=0)
            else:render(cid,notice='Статья уже изменена. Выберите актуальную.',force_keyboard=True)
            return True
    if screen=='running':
        if txt in ui.RUNNING_LINE_SWITCH:
            STORE.set_operation_display(cid,'running_single_line',int(ui.RUNNING_LINE_SWITCH[txt]));set_screen(cid,'running',running_page=0);return True
        if txt in ('◀️ Остатки','Остатки ▶️'):
            step=1 if txt.endswith('▶️') else -1
            set_screen(cid,'running',running_page=max(0,(p.get('running_page') or 0)+step))
            return True
        if txt in ui.RUNNING_SWITCH or txt in ('🧳 С резервом','💵 Без резерва'):
            set_screen(cid,'running',running_reserve=int(ui.RUNNING_SWITCH.get(txt,txt.startswith('🧳'))),running_page=0)
            return True
    if screen=='operations':
        if txt=='❌ Отмена удаления':
            STORE.cancel_bulk(cid,uid)
            render(cid)
            return True
        if re.fullmatch(r'🗑 Выбранные \(\d+\)',txt):
            confirm_selected_records(cid,uid)
            return True
        if txt=='📭 За сегодня нет расходов':
            render(cid,notice='Нет записей на сегодня.')
            return True
        visible,_=STORE.entries(cid,day,currency,p.get('operation_page') or 0,limit=ui.operation_page_limit(p,'operations'),ascending=bool(p.get('operation_ascending')))
        selected=STORE.bulk_candidates(cid,uid)
        for rec,edit_caption,delete_caption in ui.operation_caption_rows(visible,selected,bool(ui.ars_suffix(p,currency))):
            if txt==edit_caption:
                chosen=STORE.transaction_by_uid(cid,rec['uid'])
                if chosen:
                    STORE.set_state(cid,uid,'record_change',record_uid=chosen['uid'],
                                    record_revision=chosen['revision'],state_currency=currency)
                    _send_edit_template(cid,chosen,user_id=uid)
                else:render(cid,notice='Запись не найдена')
                return True
            if txt==delete_caption:
                toggle_record_selection(cid,uid,rec['uid'])
                return True
        if txt in ('◀️ Список записей','Список записей ▶️'):
            step=-1 if txt.startswith('◀️') else 1
            set_screen(cid,'operations',operation_page=max(0,(p.get('operation_page') or 0)+step))
            return True
    if screen=='bulk_confirm':
        if txt=='❌ Отмена удаления':
            STORE.cancel_bulk(cid,uid)
            set_screen(cid,'operations')
            return True
        if txt=='✅ Удалить выбранное':
            ids=STORE.bulk_candidates(cid,uid)
            st=STORE.state(cid,uid) or {}
            if st.get('action')=='bulk_confirm' and st.get('state_currency')==currency and ids:
                try:
                    deleted=STORE.bulk_delete(cid,ids,expected=STORE.bulk_snapshot(cid,uid))
                    STORE.clear_bulk(cid,uid)
                    STORE.clear_state(cid,uid)
                    MEGA.mark_dirty()
                    _sync_bulk_finance(cid,deleted)
                    set_screen(cid,'operations')
                except Exception as exc:
                    render(cid,notice='Ошибка удаления: '+str(exc)[:100])
            return True
    if txt=='🏠 Сегодня':
        STORE.clear_state(cid,uid)
        open_dashboard(cid,reset=True,force_keyboard=True)
        return True
    if txt=='⬅️ К дню':
        STORE.clear_state(cid,uid)
        open_dashboard(cid,force_keyboard=True)
        return True
    if txt=='📅 Календарь':
        STORE.clear_state(cid,uid)
        set_screen(cid,'calendar',menu_month=day[:7])
        return True
    if txt=='📊 Месяц':
        STORE.clear_state(cid,uid)
        set_screen(cid,'month',menu_month=day[:7],page=0)
        return True
    if screen=='month' and re.fullmatch(r'(?:◀️ Записи месяца|Записи месяца ▶️) · \d+',txt):
        set_screen(cid,'month',page=int(txt.rsplit(' ',1)[-1]));return True
    if screen=='month' and txt in ('◀️ Месяц','Месяц ▶️'):
        ym=p.get('menu_month') or day[:7]
        set_screen(cid,'month',menu_month=_shift_month(ym,-1 if txt=='◀️ Месяц' else 1),page=0)
        return True
    if txt in ('⬅️ Все статьи','⬅️ К статьям'):
        STORE.clear_state(cid,uid)
        open_articles(cid)
        return True
    if txt=='💱 Валюты':
        STORE.clear_state(cid,uid)
        set_screen(cid,'currencies',currency_page=0)
        return True
    if txt=='ℹ️ Помощь':
        STORE.clear_state(cid,uid)
        set_screen(cid,'help')
        return True
    if txt=='➕ Операция':
        STORE.clear_state(cid,uid)
        set_screen(cid,'add')
        return True
    if txt=='📤 Экспорт':
        try:export_business_archive(cid,uid)
        except Exception as exc:
            LOG.warning('Business export failed: %s',type(exc).__name__)
            render(cid,notice='Экспорт не удался: проверьте MEGA и журнал.')
        return True
    if txt=='❌ Отмена':
        prior_state=STORE.state(cid,uid) or {}
        STORE.clear_state(cid,uid)
        if prior_state.get('action') in ('report_dates','report_from','report_to','report_min','report_max'):
            set_screen(cid,'report_filter')
        elif screen in ('report_filter','report_category_picker','category_sort') or prior_state.get('action') in ('report_ids','report_category','category_full_add','new_name','new_words'):
            open_articles(cid)
        elif prior_state.get('action') in ('reserve_add','reserve_edit','reserve_delete','reserve_change','reserve_list'):
            set_screen(cid,'reserve')
        elif screen=='fin_prompt':
            set_screen(cid,'operations' if (p.get('category_id') is None) else 'reserve')
        elif p.get('category_id') and STORE.category(cid,p['category_id'],currency):
            show_category(cid,p['category_id'])
        else:
            open_articles(cid)
        return True

    # Calendar and day navigation.
    if txt in ('◀️ День','День ▶️') and screen in ('day','day_full','operations','running'):
        delta=-1 if txt=='◀️ День' else 1
        try:new_day=date.fromordinal(date.fromisoformat(day).toordinal()+delta).isoformat()
        except (ValueError,OverflowError):new_day=day
        STORE.clear_bulk(cid,uid) if screen=='operations' else None
        set_screen(cid,screen if screen in ('operations','running') else 'day',
                   view_date=new_day,page=0,operation_page=0,running_page=0)
        return True
    if screen=='calendar':
        if txt in ('◀️ Месяц','Месяц ▶️'):
            ym=p.get('menu_month') or day[:7]
            set_screen(cid,'calendar',menu_month=_shift_month(ym,-1 if txt=='◀️ Месяц' else 1))
            return True
        if txt in ('·','Пн','Вт','Ср','Чт','Пт','Сб','Вс'):return True
        if re.fullmatch(r'(?:✅)?(?:•)?\d{1,2}',txt):
            ym=p.get('menu_month') or day[:7]
            try:
                selected=date.fromisoformat(ym+f'-{int(txt.removeprefix("✅").removeprefix("•")):02d}')
            except ValueError:return True
            set_screen(cid,'day',view_date=selected.isoformat(),page=0)
            return True

    # Currencies selectable directly from the day keyboard or the picker.
    m=re.fullmatch(r'(?:✅|💱) ([A-Z]{3,10})',txt)
    if m and screen in ('day','day_full','currencies','reserve','running','articles_report',
                       'categories','category','operations','month','currency_mode','report_category_picker'):
        code=m.group(1)
        STORE.ensure_currency(cid,code)
        STORE.clear_state(cid,uid)
        STORE.clear_bulk(cid,uid)
        STORE.switch_currency_panel(cid,code)
        render(cid,force_keyboard=True)
        return True
    if screen=='currencies' and txt in ('◀️ Валюты','Валюты ▶️'):
        step=-1 if txt=='◀️ Валюты' else 1
        set_screen(cid,'currencies',currency_page=max(0,min(10000,(p.get('currency_page') or 0)+step)))
        return True

    if screen in ('categories','articles_report'):
        m=re.fullmatch(r'📁 (\d+) · .+',txt)
        if m:
            catid=int(m.group(1))
            if STORE.category(cid,catid,currency):show_category(cid,catid)
            return True
        if txt=='➕ Новая статья':
            STORE.set_state(cid,uid,'category_full_add',state_currency=currency)
            set_screen(cid,'prompt',category_id=None)
            return True
        if txt=='↕️ Порядок статей':
            STORE.clear_state(cid,uid)
            set_screen(cid,'category_sort')
            return True

    if screen=='category_sort':
        m=re.fullmatch(r'↕️ #(\d+) · .*',txt)
        if m:
            catid=int(m.group(1))
            if STORE.category(cid,catid,currency):
                STORE.set_state(cid,uid,'category_sort_pick',catid=catid,state_currency=currency)
                render(cid,force_keyboard=True)
            return True
        m=re.fullmatch(r'Позиция (\d+)',txt)
        if m:
            st=STORE.state(cid,uid) or {}
            if st.get('action')=='category_sort_pick' and st.get('state_currency')==currency:
                try:
                    STORE.reorder_category(cid,currency,st['category_id'],int(m.group(1)))
                    MEGA.mark_dirty()
                    STORE.clear_state(cid,uid)
                    render(cid,force_keyboard=True)
                except ValueError as exc:render(cid,notice=str(exc))
            return True

    if screen=='category':
        catid=p.get('category_id')
        if catid==0:
            if txt=='📚 Отчёт без статьи':
                open_articles(cid,report_category=0,report_page=0);return True
            if txt in ('✏️ Название и ключи','✏️ Название','🔑 Ключевые слова','🗑 Удалить статью'):return True
        if txt=='✏️ Название и ключи' and STORE.category(cid,catid,currency):
            STORE.set_state(cid,uid,'category_full_edit',catid=catid,state_currency=currency)
            set_screen(cid,'prompt')
            return True
        if txt=='✏️ Название' and STORE.category(cid,catid,currency):
            STORE.set_state(cid,uid,'edit_name',catid)
            set_screen(cid,'prompt')
            return True
        if txt=='🔑 Ключевые слова' and STORE.category(cid,catid,currency):
            STORE.set_state(cid,uid,'edit_words',catid)
            set_screen(cid,'prompt')
            return True
        if txt=='🗑 Удалить статью' and STORE.category(cid,catid,currency):
            set_screen(cid,'confirm')
            return True
        if txt in ('◀️ Записи статьи','Записи статьи ▶️'):
            step=-1 if txt=='◀️ Записи статьи' else 1
            set_screen(cid,'category',category_page=max(0,min(10000,(p.get('category_page') or 0)+step)))
            return True

    if screen=='confirm' and txt=='✅ Удалить статью':
        catid=p.get('category_id')
        if catid:
            STORE.delete_category(cid,catid,currency)
            MEGA.mark_dirty()
        STORE.clear_state(cid,uid)
        open_articles(cid,category_id=None,report_category=None,report_page=0)
        return True
    return False


def handle_finance_message(msg, pre_parsed=None):
    chat=msg.get('chat') or {}
    cid=chat.get('id')
    sender=msg.get('from') or {}
    if cid is None or not can_manage(cid,sender.get('id',0),chat.get('type') or ('group' if int(cid)<0 else 'private')):return
    mid=msg.get('message_id')
    txt=(msg.get('text') or '').strip()
    if not txt:return
    uid=sender['id']
    if not msg.get('_expiry_checked') and _expire_interface(cid,uid,txt):return
    _cancel_edit(cid,uid,txt)
    cmd=txt.split(' ',1)[0].split('@',1)[0].lower()
    if cmd in {'/start','/today','/balance'}:
        STORE.clear_state(cid,uid)
        open_dashboard(cid,reset=True,force_keyboard=True)
        delete_input(cid,mid,True)
        return
    if cmd=='/calendar':
        handle_menu(cid,uid,'📅 Календарь')
        delete_input(cid,mid,True)
        return
    if cmd in {'/categories','/category'}:
        handle_menu(cid,uid,'📁 Статьи')
        delete_input(cid,mid,True)
        return
    if cmd=='/help':
        handle_menu(cid,uid,'ℹ️ Помощь')
        delete_input(cid,mid,True)
        return
    if cmd=='/restore':
        restore_menu_action(cid,uid,'/restore',msg.get('reply_to_message'),chat.get('type'))
        delete_input(cid,mid,True)
        return
    if cmd in ('/export','/export_csv'):
        try:
            if cmd=='/export':export_business_archive(cid,uid)
            else:export_csv(cid)
        except Exception as exc:
            LOG.warning('Export failed: %s',type(exc).__name__)
            render(cid,notice='Экспорт не удался: проверьте MEGA и журнал.')
        return

    if handle_menu(cid,uid,txt,msg.get('reply_to_message'),chat.get('type')):
        msg['_control_consumed']=True
        # Delete only the consumed command, not the financial/source message.
        delete_navigation_input(cid,mid)
        return
    if google_menu.consume(__import__(__name__),cid,uid,txt):
        msg['_control_consumed']=True
        return
    if consume_peer_state(cid,uid,txt):
        msg['_control_consumed']=True
        delete_input(cid,mid,False)
        return
    _drop_unmarked_edit(cid,uid,txt)
    state_for_edit=STORE.state(cid,uid)
    if (_edit_body_header_present(txt) and
            (not state_for_edit or state_for_edit.get('action') not in ('record_change','remote_record_change'))):
        msg['_control_consumed']=True
        if not _consume_direct_uid_edit(cid,uid,txt,mid):
            render(cid,notice='Неверный шаблон исправления. Откройте запись заново.')
        return
    if state_for_edit and state_for_edit.get('action')=='record_change':
        msg['_control_consumed']=True
        consume_finance_state(cid,uid,txt,mid)
        return
    if consume_finance_state(cid,uid,txt,mid):
        msg['_control_consumed']=True
        if not STORE.state(cid,uid):delete_input(cid,mid,not REQUIRE_BACKUP_FOR_DELETE)
        return
    if consume_category_state(cid,uid,txt):
        # On a free, ephemeral Render disk, keep unprotected category edits.
        MEGA.mark_dirty()
        delete_input(cid,mid,not REQUIRE_BACKUP_FOR_DELETE)
        return

    rules=chat_rules(cid)
    mode=effective_finance_mode(cid,rules) if rules else 'off'
    if mode=='off':return
    txs=parse_message_finance(cid,txt) if pre_parsed is None else pre_parsed
    if not txs:return
    day=finance_day(msg)
    event_key=f'tg:{cid}:{mid}'
    previous_screen=STORE.panel(cid).get('view_screen')
    business_cid=STORE.finance_id(cid)
    inserted=store_message_finance(cid,event_key,day,txs,mid)
    if inserted:
        MEGA.mark_dirty()
        if msg.get('_has_forward_routes'):
            # Dispatch immediately after local SQL COMMIT, before Telegram UI calls.
            chat_engine(cid).schedule(msg,txs,day,on_complete=lambda: _after_forward_complete(cid,mid,day,txs,event_key,business_cid),routes=msg.get('_route_rows'))
            msg['_forward_scheduled']=True
        if msg.get('_has_forward_routes'):
            # Source must remain available to Telegram copyMessage until all
            # outgoing deliveries complete; never delete it prematurely.
            pass
        elif backup_chat_enabled() and system_owner(chat_owner(cid)):
            def protect():
                ack=archive_remote(cid,mid,day,txs,event_key,business_cid)
                delete_input(cid,mid,ack)
            threading.Thread(target=protect,daemon=True,name=f'protect-{cid}-{mid}').start()
        else:
            delete_input(cid,mid,False)
        refresh_shared_peer(cid)
        # panel_write compares the actual acknowledged keyboard; no separate currency scan.
        STORE.clear_state(cid,uid)
        active_currency=STORE.panel(cid).get('currency') or 'ARS'
        active_mode=STORE.currency_view_mode(cid,active_currency,mode)
        if active_mode in ('visible','compact') and active_currency in {t.currency for t in txs}:
            open_dashboard(cid,reset=True,bump_after=True)
        elif previous_screen in ('day','day_full') and active_mode in ('visible','compact'):
            render(cid,bump_after=True)


def _after_forward_complete(cid,mid,day,tx,event_key,business_cid=None):
    if backup_chat_enabled() and system_owner(chat_owner(cid)):
        ack=archive_remote(cid,mid,day,tx,event_key,business_cid)
        delete_input(cid,mid,ack)
    else:
        delete_input(cid,mid,False)


def _routing_control(text):
    s=(text or '').strip()
    if not s:return False
    if re.fullmatch(r'[+−–-]?\s*\d+(?:[.,]\d+)*',s):return False
    if s in OWNER_SCOPE_BUTTONS or s in reminders.BUTTONS or s in ui.INTERFACE_CONTROLS or s.startswith('⏰ '):return True
    if (google_menu.navigation_control(s) or s in google_menu.BUTTONS or s in ui.KEYBOARD_CONTROLS or s in ui.OP_STYLE_CONTROLS or s in ui.PEER_SWITCH or s in ui.RUNNING_SWITCH or s in ui.RUNNING_LINE_SWITCH or s.startswith('Записи месяца ▶️ · ') or s in forwarding_handlers.forwarding_ui.PAIR_SWITCHES):return True
    if re.match(r'^https://docs\.google\.com/spreadsheets/',s,re.I):return True
    if s.startswith('✏️UID:') or re.match(r'^@[A-Za-z0-9_]{5,32}\s+✏️UID:',s) or s.startswith('📭 '):return True
    if s in ('Пн','Вт','Ср','Чт','Пт','Сб','Вс') or re.fullmatch(r'(?:✅)?•\d{1,2}',s):return True
    if s.startswith('/') or s in ('🏠 Сегодня','🔁 Пересылка','💰 Финансы чатов','ℹ️ Помощь','⚙️ Настройки'):
        return True
    prefixes=('◀️','⬅️','День ▶️','📅 Календарь','📊 Месяц','Месяц ▶️','💱 Валюты','📁 Статьи',
        '📁 ', '📤 ','📥 ','🔗 ','💼 Чат','✅ ','⬜ ','🔕 ','⛔ ',
        '➕ Новая связь','➕ Новая статья','↕️ ','Позиция ','Фильтр статей ▶️','📋 Пары чатов','🗑 Удалить связь','❌ ',
        '⏩️','⏪️','🔄 ','💰 ','📤 Экспорт','♻️ ','➕ Операция',
        '📝 ','Убрать валюты ▶️','🧠 ','🔄 Обновить память','👀 ','📲 ','🔍 ','📊 ','🔑 ','💵 ','📣 ','🧹 ','📚 ','📆 ','🧳 ','🧮 ','📌 ','🔎 ','✏️ ','🗑 ','✅🗑 ','📋 ','📅 ','Отчёт ▶️','Остатки ▶️','Список записей ▶️','Записи статьи ▶️','Статьи ▶️','Валюты ▶️','Список ▶️','Источники ▶️','🔔 ','⏱ ','🌐 ','📡 ','☁️ ','📂 ','🔃 ','📁 MEGA ','📸 ','⬆️ MEGA','⬅️ Второй сервер','⬅️ Настройки','MEGA ▶️')
    return s.startswith(prefixes)


def _telegram_relay_payload(msg):
    """Content copied/forwarded into this chat, not an instruction to this bot.

    Bot API exposes the *original* origin, but the actionable source is always
    msg['chat'] + msg['message_id'].  Never forward from forward_origin.chat.
    """
    return bool(any(msg.get(k) for k in (
        'forward_origin', 'forward_from', 'forward_from_chat',
        'forward_sender_name', 'forward_date', 'is_automatic_forward', 'via_bot')))


def _bot_origin(msg):
    origin=msg.get('forward_origin') or {}
    return any(bool((x or {}).get('is_bot')) for x in (msg.get('from'),msg.get('via_bot'),msg.get('forward_from'),origin.get('sender_user'))) or bool(msg.get('via_bot'))

def _own_bot_post(msg):
    sender=msg.get('from') or {}
    bot_id=BOT_TOKEN.split(':',1)[0]
    return bool(sender.get('is_bot') and bot_id.isdecimal() and str(sender.get('id'))==bot_id)

def _mini_bot_route_allowed(cid,msg):
    if _own_bot_post(msg):return False
    return not _bot_origin(msg) or bool(OWNER_ID and system_routes().get_setting(cid,'forward_bot_messages','0')=='1')

def _content_payload_present(msg, text=''):
    return bool(text or msg.get('caption') or any(k in msg for k in (
        'photo', 'document', 'video', 'video_note', 'voice', 'audio',
        'sticker', 'animation', 'location', 'venue', 'contact',
        'poll', 'dice', 'game', 'story', 'paid_media')))


def _forwarded_user_content(msg, uid, chat_type):
    """Route a user's Telegram forward as data, never as a menu/button command.

    Configured routes are global-owner-controlled.  Existing chat-finance
    permissions are checked independently and do not authorize routing.
    """
    cid=int(msg['chat']['id'])
    mid=int(msg['message_id'])
    raw=msg.get('text') or msg.get('caption') or ''
    if not _content_payload_present(msg,raw):return False
    # Persist the authorized source finance record first. ForwardEngine's
    # destination finance linkage looks up its immutable source UID, so routing
    # before this SQL COMMIT would race and lose that link.
    inserted=0
    if _user_can_process(cid,uid,chat_type):
        rules=chat_rules(cid)
        if (rules and rules.registered(cid) and effective_finance_mode(cid,rules)!='off'
                and (can_manage(cid,uid,chat_type) or
                     (chat_type in ('group','supergroup') and ALLOW_GROUP_FINANCE))):
            txs=parse_message_finance(cid,raw)
            if txs:
                inserted=store_message_finance(cid,f'tg:{cid}:{mid}',finance_day(msg),txs,mid)
                if inserted:
                    MEGA.mark_dirty()
                    if effective_finance_mode(cid,rules) in ('visible','compact'):_forward_panel_changed(cid)
                    refresh_shared_peer(cid)
    # Route using the *receiving* chat's rules even when its finance manager
    # is a different person, or the forwarded text looks like a menu button.
    routed=forward_without_finance_owner(msg,raw)
    return routed or bool(inserted)


def forward_without_finance_owner(msg, txt=''):
    """Ordinary/finance-copy routing from an unclaimed group.

    Forwarding owner is globally defined by OWNER_ID. This helper intentionally
    never creates local ledger entries or grants group finance access; it merely
    dispatches an explicitly configured route after short per-source SQL work.
    """
    cid=int((msg.get('chat') or {}).get('id') or 0)
    if not OWNER_ID or not cid:return False
    # UI captions and commands are only controls when *typed here*, not when
    # arriving as a Telegram forward, automated bot post or channel post.
    sender=msg.get('from') or {}
    external=(_telegram_relay_payload(msg) or sender.get('is_bot') or
              msg.get('sender_chat') or not sender.get('id'))
    if _routing_control(txt) and not external:return False
    if not _content_payload_present(msg,txt):return False
    rules=system_routes()
    if not rules.registered(cid):return False
    routes=unified_routes(cid)
    if not routes:return False
    txs=parse_financial_message(txt or msg.get('caption',''),allow_legacy=FINANCE_LEGACY_INPUT)
    return bool(chat_engine(cid).schedule(msg,txs,finance_day(msg),routes=routes))


def _user_can_process(cid,uid,chat_type):
    if chat_type=='private':return int(cid)==int(uid)
    if chat_type not in ('group','supergroup'):return False
    controlling=chat_owner(cid)
    return system_group_access(cid) or (controlling is not None and tenant_rules(controlling).registered(cid))


def _finance_change(cid,old,tx=None,delete=False,expected_revision=None,new_day=None):
    """Source edits update all deliveries; cross-owner copy edits stay local."""
    link=re.fullmatch(r'fwd:(-?\d+):(\d+):(-?\d+)(:p[2-4])?',old['event_key'])
    if link and not delete:
        src,mid,dst=map(int,link.groups()[:3]);suffix=link.group(4) or ''
        owner=chat_owner(cid)
        if dst==STORE.finance_id(cid) and STORE.finance_id(src)!=STORE.finance_id(cid) and owner is not None and same_owner_domain(chat_owner(src),owner):
            engine=chat_engine(src)
            if engine and any(int(r['dest_chat'])==dst and r['finance_enabled'] and int(r['dest_message'] or 0)==int(old['source_message_id']) for r in engine.rules.deliveries(src,mid)):
                local=STORE.transaction_by_uid(cid,old['uid'])
                if not local or (expected_revision is not None and local['revision']!=int(expected_revision)):
                    raise ValueError('Запись была изменена. Откройте её заново.')
                original=STORE.transaction_by_key(src,f'tg:{src}:{mid}{suffix}')
                if original:
                    changed=STORE.edit_transaction_by_uid(src,original['uid'],tx,day=new_day,expected_revision=original['revision'])
                    if changed:
                        MEGA.mark_dirty()
                        try:
                            rows=STORE.message_transactions(src,f'tg:{src}:{mid}')
                            if STORE.sync_linked_parts(cid,f'fwd:{src}:{mid}:{dst}',src,engine.source_parts(rows),int(old['source_message_id'])):MEGA.mark_dirty()
                        finally:_schedule_link_change(src,mid,None,new_day or old['day_key'],source_backed=True,refresh_source=True)
                        return True
                    return False
    if delete:
        changed=STORE.delete_transaction_by_uid(cid,old['uid'],expected_revision=expected_revision)
    else:
        changed=STORE.edit_transaction_by_uid(cid,old['uid'],tx,day=new_day,
                                              expected_revision=expected_revision)
    if not changed:return False
    MEGA.mark_dirty(STORE.finance_id(cid),'finance')
    # A cross-owner forwarded edit/delete stays local; a later source edit wins.
    if old['event_key'].startswith('fwd:'):
        refresh_shared_peer(cid);return True
    origin=re.fullmatch(r'tg:(-?\d+):(\d+)(?::p[2-4])?',old['event_key'])
    if origin:
        source,origin_mid=map(int,origin.groups())
        if ledger_source_allowed(cid,source):
            _schedule_link_change(source,origin_mid,None,new_day or old['day_key'],source_backed=True)
    refresh_shared_peer(cid)
    return True


def _schedule_link_change(src,mid,tx,day,delete=False,*,source_backed=False,refresh_source=False):
    engine=chat_engine(src)
    if engine is not None:
        def work():
            engine.propagate_finance_change(src,mid,tx,day,delete,source_backed=source_backed)
            if refresh_source:_forward_panel_changed(src)
        threading.Thread(target=work,daemon=True,name=f'fin-change-{src}-{mid}').start()


def _register_group_verified(cid,uid,chat,notify=False,
                             _tg=None,_directory=None,_rules=None,_mega=None):
    """Attach group to any real Telegram admin; never require OWNER_ID.

    Called explicitly in /register, or asynchronously after an inbound event.
    Both bot participation and account admin privileges are verified before a
    tenant_owner_id row is written. This does not grant access to bystanders.
    """
    telegram=_tg if _tg is not None else TG
    directory=_directory if _directory is not None else tenant_directory()
    rules=_rules if _rules is not None else tenant_rules(uid)
    mega=_mega if _mega is not None else MEGA
    try:
        existing=directory.owner(cid)
        if existing is not None and existing!=int(uid):
            if not same_owner_domain(existing,uid):return False
            rules=tenant_rules(existing)
        me=telegram.call('getMe',timeout=8)
        bot_id=int(me['id'])
        b=telegram.call('getChatMember',{'chat_id':cid,'user_id':bot_id},timeout=8)
        m=telegram.call('getChatMember',{'chat_id':cid,'user_id':int(uid)},timeout=8)
        status=(b or {}).get('status')
        bot_ok=status in ('member','administrator','creator') or (
            status=='restricted' and (b or {}).get('is_member'))
        manager_ok=(m or {}).get('status') in ('administrator','creator')
        if system_routes().catalog_status(cid)=='left':
            return False  # Later bot-left update outranks any in-flight admin verification.
        if not bot_ok or not manager_ok:
            if notify:safe_call('sendMessage',{'chat_id':cid,
                'text':'❌ Подключить группу может её администратор, когда бот состоит в группе.'})
            return False
        directory.claim(cid,existing if existing is not None else uid,rules)
        rules.remember(cid,chat.get('title') or str(cid),chat.get('type'))
        mega.mark_dirty()
        if telegram is TG and directory is tenant_directory():mini_group.publish(__import__(__name__),cid)
        return True
    except ValueError:
        if notify:safe_call('sendMessage',{'chat_id':cid,
            'text':'❌ Группа уже подключена к другому администратору.'})
    except Exception as exc:
        LOG.warning('Telegram group registration failed group=%s reason=%s',cid,type(exc).__name__)
        if notify:safe_call('sendMessage',{'chat_id':cid,
            'text':'❌ Не удалось подтвердить права администратора или доступ бота.'})
    return False


def _user_attach_group_from_private(uid, group_id):
    """A user can connect THEIR group finances; never configure global routes."""
    uid=int(uid)
    try:
        gid=int(str(group_id).strip())
        if gid>=0:raise ValueError('group_id')
        existing=tenant_directory().owner(gid)
        if existing is not None and not same_owner_domain(existing,uid):raise ValueError('already_claimed')
        chat=TG.call('getChat',{'chat_id':gid},timeout=8)
        if not isinstance(chat,dict) or chat.get('type') not in ('group','supergroup'):
            raise ValueError('not_group')
        if int(chat.get('id') or 0)!=gid:raise ValueError('mismatch')
        me=TG.call('getMe',timeout=8)
        self_member=TG.call('getChatMember',{'chat_id':gid,'user_id':int(me['id'])},timeout=8)
        user_member=TG.call('getChatMember',{'chat_id':gid,'user_id':uid},timeout=8)
        bstatus=(self_member or {}).get('status')
        if (bstatus not in ('creator','administrator','member') and
            not (bstatus=='restricted' and self_member.get('is_member'))):raise ValueError('bot_absent')
        if (user_member or {}).get('status') not in ('creator','administrator'):
            raise ValueError('admin_required')
        account=existing if existing is not None else uid
        rules=tenant_rules(account)
        tenant_directory().claim(gid,account,rules)
        rules.remember(gid,chat.get('title') or str(gid),chat['type'])
        remember_for_system_owner(gid,chat)
        MEGA.mark_dirty()
        mini_group.publish(__import__(__name__),gid)
        render(uid,force_keyboard=True,notice='✅ Группа подключена. Её финансы доступны вам; пересылку настраивает владелец бота.')
        return True
    except (TypeError,ValueError,TelegramError) as exc:
        LOG.info('User group attach rejected uid=%s reason=%s',uid,type(exc).__name__)
        render(uid,force_keyboard=True,notice='❌ Группа не подключена. Проверьте ID и права администратора для себя и бота.')
        return False


def _register_group_from_command(cid,uid,chat):
    return _register_group_verified(cid,uid,chat,notify=True)


def _in_owner_scope(func):
    # Pin only the authorized private chat for the duration of a single update.
    # Background forwarding uses actual persisted delivery IDs instead.
    def wrapped(payload,*args,**kwargs):
        msg=payload.get('message') or {} if func.__name__=='handle_callback' else payload
        cid=(msg.get('chat') or {}).get('id')
        if cid is None:return func(payload,*args,**kwargs)
        if STORE.scope_resolver is None:return func(payload,*args,**kwargs)
        token=BUSINESS_SCOPE.set((STORE,int(cid),business_id(cid)))
        try:return func(payload,*args,**kwargs)
        finally:BUSINESS_SCOPE.reset(token)
    return wrapped


def change_additional_owner(value):
    rules=system_routes();previous,active=rules.owner_binding()
    rules.set_setting(OWNER_ID,'additional_owner_id',str(value))
    if active and previous!=int(value):
        current=BUSINESS_SCOPE.get()
        if current and current[0] is STORE and current[1]==previous:
            BUSINESS_SCOPE.set((STORE,previous,previous))
        if STORE._file(previous,'ui').is_file():
            _remove_edit_prompt(previous,previous)
            STORE.clear_owner_navigation(previous,previous)
            PANEL_UI.refresh(STORE,previous)
            # Old inline message IDs cannot be accepted after loss of authority.
            STORE.update_panel(previous,message_id=None,view_screen='day')


def _switch_owner_scope(cid,uid,txt):
    if txt not in OWNER_SCOPE_BUTTONS:return False
    # Consume even stale buttons after revocation. Never parse them as finance.
    if int(cid)!=int(uid) or int(uid)==OWNER_ID or not system_owner(uid):return True
    if STORE.panel(cid).get('view_screen')!='business_modes':return True
    enabled=txt==OWNER_SHARED_ON
    if cid in RESTORE_BUSY or cid in RESTORE_PENDING:
        render(cid,notice='Сначала отмените или завершите восстановление.');return True
    _remove_edit_prompt(cid,uid)
    STORE.clear_state(cid,uid);STORE.cancel_bulk(cid,uid)
    STORE.clear_owner_navigation(cid,uid)
    try:system_routes().set_unified_owner(uid,enabled)
    except ValueError:
        open_dashboard(cid,reset=True,force_keyboard=True,notice='Права изменились.');return True
    MEGA.mark_dirty()
    token=BUSINESS_SCOPE.set((STORE,int(cid),business_id(cid)))
    try:
        PANEL_UI.refresh(STORE,cid)
        STORE.update_panel(cid,view_screen='business_modes')
        render(cid,force_keyboard=True,bump=True)
    finally:BUSINESS_SCOPE.reset(token)
    return True


@_in_owner_scope
def handle_message(msg):
    chat=msg.get('chat') or {};sender=msg.get('from') or {}
    cid=chat.get('id');uid=sender.get('id');mid=msg.get('message_id')
    if cid is None or mid is None:return
    cid=int(cid)
    # Automated senders (including sender_chat / anonymous admins) are
    # eligible for configured content forwarding but NEVER bot commands,
    # tenant registration, finance UI control, or admin privileges.
    if not uid or sender.get('is_bot') or msg.get('sender_chat'):
        text=(msg.get('text') or msg.get('caption') or '')
        forward_without_finance_owner(msg,text)
        return
    uid=int(uid)
    chat_type=chat.get('type') or ('private' if cid>0 else 'group')
    if chat_type=='private' and uid!=cid:return
    if not _telegram_relay_payload(msg) and STORE._file(cid,'ui').is_file() and can_manage(cid,uid,chat_type):
        web_panel=STORE.panel(cid)
        if web_panel.get('web_menu_active'):
            waiting=STORE.state(cid,uid)
            if not STORE.leave_web_menu(cid,uid,web_panel.get('web_menu_nonce','')):
                open_dashboard(cid,notice='Меню изменилось. Повторите действие.',force_keyboard=True);return
            # Never route an old web-form answer or an old Telegram menu caption
            # to a different screen (or to the finance parser).
            value=(msg.get('text') or '').strip()
            if value and (waiting or (_routing_control(value) and not value.startswith('/'))):
                open_dashboard(cid,notice='Управление вернулось в Telegram. Выберите действие заново.',force_keyboard=True)
                return
    if (cid,uid) in _EDIT_PROMPTS or chat_type=='private' or same_owner_domain(chat_owner(cid),uid):
        if not _telegram_relay_payload(msg) and _expire_interface(cid,uid,msg.get('text') or ''):
            return
        _cancel_edit(cid,uid,'' if _telegram_relay_payload(msg) else (msg.get('text') or ''))
        msg['_expiry_checked']=True
    # A user can forward *any* text including '/start' and captions matching
    # buttons. Never execute these foreign strings as control instructions;
    # retain normal local finance parsing where the user has permissions.
    if _telegram_relay_payload(msg):
        remember_for_system_owner(cid,chat,sender)
        _forwarded_user_content(msg,uid,chat_type)
        return
    txt=(msg.get('text') or '').strip()
    cmd=txt.split(' ',1)[0].split('@',1)[0].lower()
    if txt in OWNER_SCOPE_BUTTONS:
        _switch_owner_scope(cid,uid,txt);delete_navigation_input(cid,mid);return

    # Group migration cannot silently redirect finance/forwarding to the new ID.
    migrated_to=msg.get('migrate_to_chat_id')
    if chat_type in ('group','supergroup') and migrated_to:
        controlling=chat_owner(cid)
        if controlling:
            rules=tenant_rules(controlling)
            try:
                new_cid=int(migrated_to)
                changed=rules.observe(new_cid,chat.get('title'),'supergroup',source='migration')
                suspended=rules.suspend(cid,'group_migrated')
                if changed or suspended:MEGA.mark_dirty()
            except (TypeError,ValueError):pass
        if system_routes().catalog_seen(cid,chat.get('title') or str(cid),chat_type,status='left'):
            MEGA.mark_dirty()
        try:
            if system_routes().observe(int(migrated_to),chat.get('title') or str(migrated_to),'supergroup',source='migration'):
                MEGA.mark_dirty()
        except (ValueError,TypeError):pass
        return

    remember_for_system_owner(cid,chat,sender)

    if chat_type in ('group','supergroup'):
        controlling=chat_owner(cid)
        if controlling is None:
            # Legacy service administrator retains his existing implicit group
            # ownership path. All OTHER accounts remain independent of OWNER_ID
            # and require Telegram admin verification before assignment.
            if system_owner(uid):
                rules=tenant_rules(uid)
                tenant_directory().claim(cid,uid,rules)
                rules.remember(cid,chat.get('title') or str(cid),chat_type)
                MEGA.mark_dirty()
                controlling=uid
            if controlling is None and cmd in ('/start','/register'):
                if _register_group_from_command(cid,uid,chat):
                    open_dashboard(cid,reset=True,force_keyboard=True,notice='Группа подключена. Настройте пересылки из личного чата бота.')
                return
            if controlling is None:
                # Observe first; an admin can be verified in a separate network
                # contour, without OWNER_ID joining and without slowing input.
                if tenant_rules(uid).observe(cid,chat.get('title'),chat_type):MEGA.mark_dirty()
                # Auto-check only accounts which have opened their private bot.
                # Other participants may still use /register explicitly.
                if tenant_rules(uid).account_started():
                    _background_group_claim(cid,uid,chat)
                forward_without_finance_owner(msg,txt)
                return
        rules=tenant_rules(controlling)
        if rules.observe(cid,chat.get('title'),chat_type):MEGA.mark_dirty()
        if not rules.registered(cid):
            forward_without_finance_owner(msg,txt)
            return
        if cmd in ('/start','/register'):
            if can_manage(cid,uid,chat_type):
                PANEL_UI.refresh(STORE,cid)
                open_dashboard(cid,reset=True,force_keyboard=True)
            else:
                safe_call('sendMessage',{'chat_id':cid,'text':'Для собственных финансов и настроек откройте личный чат с ботом и нажмите /start.'})
            return
    elif chat_type=='private':
        rules=tenant_rules(uid)
        # Persist private-account registration once; every user owns their own DB.
        if not rules.account_started():
            if rules.remember(cid,sender.get('first_name') or f'Личный чат {cid}','private'):
                MEGA.mark_dirty()
        if cmd=='/start':
            PANEL_UI.refresh(STORE,cid)
            STORE.clear_state(cid,uid)
            open_dashboard(cid,reset=True,force_keyboard=True,
                notice=('Системный владелец: доступны все бизнес-модули и общие настройки сервиса.' if system_owner(uid) else 'Ваши финансы отдельные. Владелец сервиса может включать пересылку сообщений чатов.'))
            return
        if cmd=='/app':
            mini_app.launch(__import__(__name__),cid,uid);return
        if txt and _consume_remote_edit_from_private(cid,uid,txt,mid):
            msg['_control_consumed']=True
            return
    else:
        return

    if msg.get('chat_shared'):
        if int((msg['chat_shared'] or {}).get('request_id') or 0)==2655 and forwarding_owner(uid):
            forwarding_handlers.handle_chat_shared(__import__(__name__),msg)
        elif chat_type=='private' and int((msg['chat_shared'] or {}).get('request_id') or 0)==2688:
            _user_attach_group_from_private(uid,(msg['chat_shared'] or {}).get('chat_id'))
        return

    if cmd=='/app':
        if can_manage(cid,uid,chat_type):mini_app.launch(__import__(__name__),cid,uid)
        return
    manager=can_manage(cid,uid,chat_type)
    panel=STORE.panel(cid) if manager else {}
    screen=panel.get('view_screen')
    if manager and chat_type=='private' and (screen in forwarding_handlers.SCREENS or screen in ('memory','peer_settings','peer_interval','peer_url','mega_home','mega_list')) and not system_private(cid,uid):
        STORE.clear_state(cid,uid);open_dashboard(cid,reset=True,force_keyboard=True,notice='Системный доступ отключён. Откройте нужный раздел заново.')
        return
    if manager and screen=='timer_item' and re.fullmatch(r'\d{1,5}',txt):
        _timer_menu(cid,uid,'⏱ '+txt+' сек',chat_type);delete_navigation_input(cid,mid);return
    if manager and _timer_menu(cid,uid,txt,chat_type):delete_navigation_input(cid,mid);return
    if manager and (txt in ui.INTERFACE_CONTROLS or txt in ui.KEYBOARD_CONTROLS or (txt in ('⚙️ Настройки','⬅️ Настройки') and screen=='reminder')):
        handle_menu(cid,uid,txt,chat_type=chat_type);delete_navigation_input(cid,mid);return
    if manager and (cmd in ('/export','/export_csv') or txt=='📤 Экспорт'):
        STORE.clear_state(cid,uid);STORE.cancel_bulk(cid,uid)
        try:
            if cmd=='/export_csv':export_csv(cid)
            else:export_business_archive(cid,uid)
        except Exception as exc:
            LOG.warning('Export failed: %s',type(exc).__name__)
            render(cid,notice='Экспорт не удался: проверьте MEGA и журнал.')
        delete_navigation_input(cid,mid);return
    if manager and txt.startswith('⏰ ') and txt!=reminders.REMINDERS:
        if screen=='reminder':
            action=STORE.interface_action(cid,reminders.button_key(txt))
            if action and action.startswith(('rem:','dsp:')):
                STORE.touch_deadline(cid,uid,'reminder')
                STORE.mark_reminder_input(cid,mid)
                reminder_ui_action(cid,uid,action,chat_type,panel.get('message_id'),sender)
                delete_navigation_input(cid,mid);return
        # Only known reminder controls are swallowed outside the module.
        if STORE.interface_action(cid,reminders.button_key(txt)):return
    if manager and txt in (reminders.HOME,reminders.FINANCE,reminders.REMINDERS):
        STORE.clear_state(cid,uid)
        if txt==reminders.HOME:set_screen(cid,'business_modes')
        elif txt==reminders.FINANCE:open_dashboard(cid,reset=True)
        else:
            set_screen(cid,'reminder');reminders.message(__import__(__name__),msg,open_menu=True)
        delete_navigation_input(cid,mid);return
    if manager and txt and (cmd in reminders.COMMANDS or (screen=='reminder' and txt not in ('🏠 Сегодня',reminders.FORWARD) and cmd not in ('/today','/balance'))):
        if screen!='reminder':set_screen(cid,'reminder')
        STORE.touch_deadline(cid,uid,'reminder')
        STORE.mark_reminder_input(cid,mid)
        reminders.message(__import__(__name__),msg);return
    # Telegram documents commonly have no text at all. Detect them at the
    # webhook message edge, before the finance-text/forwarding branches.
    document=msg.get('document') or {}
    if manager and document:
        filename=str(document.get('file_name') or '')
        if filename:
            try:restore.file_format(filename)
            except restore.RestoreError:pass
            else:
                if restore_menu_action(cid,uid,'♻️ Восстановить из файла',
                                       {'document':document},chat_type):
                    return  # Preview first; importing requires confirmation.
    if chat_type=='private' and txt.startswith('/addchat ') and not forwarding_owner(uid):
        _user_attach_group_from_private(uid,txt[len('/addchat '):].strip())
        return
    if chat_type=='private' and cmd in ('/forward','/finchats') and not forwarding_owner(uid):
        render(cid,notice='Пересылкой управляет только системный владелец бота.')
        return
    if manager and cmd=='/register':
        rules.remember(cid,chat.get('title') or str(cid),chat_type)
        open_dashboard(cid,notice='Чат зарегистрирован для пересылки.')
        return
    if manager and cmd in ('/finance_on','/finance_off','/finance_silent','/finance_compact'):
        scope=STORE.finance_id(cid)
        tenant_rules(scope).set_setting(scope,'finance_mode',{'/finance_on':'visible','/finance_off':'off','/finance_silent':'silent','/finance_compact':'compact'}[cmd])
        system_routes().mode_cache.pop(cid,None)
        MEGA.mark_dirty()
        open_dashboard(cid,notice='Режим финансов изменён.')
        return
    if manager and cmd in ('/fw_retry','/forward_retry') and forwarding_owner(uid):
        count=chat_engine(cid).retry_errors(cid)
        open_dashboard(cid,notice=f'Повторная отправка: {count} неудачных доставок.')
        return
    if manager and cmd=='/fincheck':
        result=STORE.verify_finance(cid)
        if result['ok']:
            render(cid,notice=f'✅ SQL-остатки совпадают. Валют: {result["currencies"]}.')
        else:
            LOG.error('Finance balance mismatch chat=%s details=%r',cid,result['mismatches'])
            render(cid,notice='⚠️ Расхождение SQL остатков, данные не менялись.')
        return
    if manager and re.match(r'^/(?:edit|delete|bulkdelete)(?:\s|$)',txt,re.I):
        render(cid,notice='Старые команды ID отключены. Используйте ✏️ Операции и кнопки записей.')
        return
    if manager and cid==uid:
        if forwarding_handlers.is_forward_caption(txt) or txt.startswith('/addchat') or screen in forwarding_handlers.SCREENS:
            if forwarding_owner(uid):
                if forwarding_handlers.handle_forward_menu(__import__(__name__),cid,uid,txt):
                    delete_navigation_input(cid,mid);return
            elif screen in forwarding_handlers.SCREENS:
                open_dashboard(cid,reset=True,notice='Доступ к пересылке закрыт.');return
            elif forwarding_handlers.is_forward_caption(txt):return
    if not _user_can_process(cid,uid,chat_type):return

    mode=effective_finance_mode(cid,rules)
    raw=txt or msg.get('caption','')
    if manager and txt:
        _drop_unmarked_edit(cid,uid,txt)
    pending_state=STORE.state(cid,uid) if manager and txt and not _routing_control(txt) else None
    if pending_state and (pending_state.get('action')=='google_period' or (pending_state.get('action')=='google_period_input' and STORE.panel(cid).get('view_screen')!='google_mode2')):pending_state=None
    txs=parse_message_finance(cid,raw) if mode!='off' and not pending_state and not _routing_control(raw) else ()
    is_control=_routing_control(txt)
    route_ok=(not is_control and not msg.get('_control_consumed') and not pending_state and (txt or msg.get('caption') or
              any(k in msg for k in ('photo','document','video','video_note','voice','audio','sticker','animation','location','venue','contact','poll','dice','game','story','paid_media'))))
    routes=unified_routes(cid) if route_ok else []
    engine=chat_engine(cid) if routes else None

    if manager:
        msg['_has_forward_routes']=bool(routes)
        msg['_route_rows']=routes
        if txt:
            handle_finance_message(msg,txs)
        elif txs:
            day=finance_day(msg);key=f'tg:{cid}:{mid}';business_cid=STORE.finance_id(cid)
            inserted=store_message_finance(cid,key,day,txs,mid)
            if inserted:
                MEGA.mark_dirty()
                if routes and engine:
                    engine.schedule(msg,txs,day,
                        on_complete=lambda: _after_forward_complete(cid,mid,day,txs,key,business_cid),routes=routes)
                    msg['_forward_scheduled']=True
                if mode in ('visible','compact'):_forward_panel_changed(cid)
                refresh_shared_peer(cid)
    elif txs and ALLOW_GROUP_FINANCE:
        inserted=store_message_finance(cid,f'tg:{cid}:{mid}',finance_day(msg),txs,mid)
        if inserted:
            MEGA.mark_dirty()
            if mode in ('visible','compact'):_forward_panel_changed(cid)
    if route_ok and routes and engine and not msg.get('_forward_scheduled') and not msg.get('_control_consumed'):
        engine.schedule(msg,txs if txs else parse_message_finance(cid,raw),finance_day(msg),routes=routes)

@_in_owner_scope
def handle_edited_message(msg):
    chat=msg.get('chat') or {};sender=msg.get('from') or {}
    cid=chat.get('id');mid=msg.get('message_id');uid=sender.get('id')
    if type(cid) is not int or type(mid) is not int:return
    kind=chat.get('type') or ('private' if cid>0 else 'group')
    if kind not in ('private','group','supergroup','channel'):return
    human=type(uid) is int and uid>0 and not sender.get('is_bot') and not msg.get('sender_chat')
    if kind=='private' and (not human or uid!=cid):return
    if mini_app.restore_scope_busy(__import__(__name__),cid):raise RuntimeError('Finance restore in progress; retry update')
    if STORE.is_reminder_input(cid,mid) or STORE.is_control_input(cid,mid):return
    key=f'tg:{cid}:{mid}'
    if int(cid)>0 and STORE.scope_resolver and system_routes().was_shared_actor(cid):
        active=STORE.finance_id(cid);raw=STORE.physical_storage()
        inactive=(OWNER_ID if active==int(cid) else int(cid))
        if inactive and inactive!=active and raw._file(inactive).is_file() and raw.message_transactions(inactive,key):
            # Mode switch is not an instruction to move or duplicate old entries.
            if not raw._file(active).is_file() or not raw.message_transactions(active,key):return
    input_rules,finance_reason=telegram_finance_policy(cid,uid,kind,msg,human)
    can_finance=input_rules is not None
    text=(msg.get('text') or msg.get('caption') or '').strip()
    if _edit_body_header_present(text) or re.search(r'(?m)^✏️UID:',text):return
    if not _telegram_relay_payload(msg) and (_routing_control(text) or text in OWNER_SCOPE_BUTTONS):return
    if human and kind in ('group','supergroup'):
        from tenant_auth import group_role
        if group_role(tenant_directory(),cid,uid) in ('viewer','blocked'):return
    if not can_finance:
        if not _mini_bot_route_allowed(cid,msg):return
        rules=system_routes()
        if rules.routes_fast(cid) or (rules._path(cid).is_file() and rules.deliveries(cid,mid)):
            txs=parse_financial_message(text,allow_legacy=FINANCE_LEGACY_INPUT)
            issue=finance_input_issue(text,txs)
            if issue:
                if human:finance_review(cid,mid,issue,txs,edited=True)
                return
            _schedule_link_change(cid,mid,txs,finance_day(msg),delete=not bool(txs))
        return
    existing=STORE.message_transactions(cid,key) if STORE._file(STORE.finance_id(cid)).is_file() else []
    txs=(parse_financial_message(text,default_currency=existing[0]['currency'],allow_legacy=FINANCE_LEGACY_INPUT)
         if existing else parse_message_finance(cid,text))
    issue=finance_input_issue(text,txs)
    if issue:
        LOG.info('FINANCE edit chat=%s msg=%s decision=needs_review',cid,mid)
        if human:finance_review(cid,mid,issue,txs,edited=True)
        return
    day=finance_day(msg)
    # Local finance must honor finance mode and participant group policy.
    rules=input_rules
    if rules is None or not rules.registered(cid):return
    local_allowed=effective_finance_mode(cid,rules)!='off' or bool(existing)
    if not txs and not existing:
        routes=system_routes()
        if not routes._path(cid).is_file() or not any(r['finance_enabled'] for r in routes.deliveries(cid,mid)):return
        _schedule_link_change(cid,mid,(),day,delete=True);return
    if local_allowed:
        changed=STORE.replace_message_transactions(cid,f'tg:{cid}:{mid}',txs,day=day,message_id=int(mid))
        LOG.info('FINANCE edit chat=%s msg=%s policy=%s parsed=%s changed=%s',cid,mid,finance_reason,len(txs),bool(changed))
        if changed:
            MEGA.mark_dirty(STORE.finance_id(cid),'finance')
            if kind=='private' and effective_finance_mode(cid,rules) in ('visible','compact'):
                deferred_call('sendMessage',{'chat_id':cid,'text':'✅ Запись изменена.' if txs else 'Запись удалена: в исправленном сообщении нет суммы.'})

    # Destination finance checkboxes are independent of source finance mode.
    _schedule_link_change(cid,mid,txs,day,delete=(not txs),source_backed=local_allowed)


def reminder_ui_action(cid,uid,action,chat_type,mid,sender=None):
    if action=='dsp:home':set_screen(cid,'business_modes');return
    if mid:reminders.callback(__import__(__name__),{'id':'lower','from':sender or {'id':uid},'message':{'chat':{'id':cid,'type':chat_type},'message_id':mid},'data':action})

def _direct_navigation(cid,uid,code,panel):
    if code in ('prev','next'):
        screen=panel.get('view_screen')
        if screen not in ('day','day_full','operations','running'):return
        if screen=='operations':STORE.clear_bulk(cid,uid)
        STORE.shift_panel_day(cid,today(),-1 if code=='prev' else 1)
        render(cid);return
    if code=='today':
        STORE.clear_state(cid,uid);open_dashboard(cid,reset=True);return
    day=panel.get('view_date') or today()
    target={'calendar':('calendar',{'menu_month':day[:7]}),'month':('month',{'menu_month':day[:7],'page':0}),
            'operations':('operations',{'operation_page':0}),'running':('running',{'running_page':0}),
            'reserve':('reserve',{}),'help':('help',{}),'settings':('settings',{}),
            'currencies':('currencies',{'currency_page':0}),'backday':('day',{})}.get(code)
    if target:
        STORE.clear_state(cid,uid);set_screen(cid,target[0],**target[1]);return
    if code=='articles':STORE.clear_state(cid,uid);open_articles(cid,reset=True)


def handle_reminder_delivery_callback(cb):
    sender=cb.get('from') or {};msg=cb.get('message') or {};chat=msg.get('chat') or {}
    cid=chat.get('id');uid=sender.get('id');mid=msg.get('message_id')
    if type(cid) is not int or not cid or type(uid) is not int or uid<=0 or sender.get('is_bot') or type(mid) is not int or mid<=0:
        if cb.get('id'):deferred_call('answerCallbackQuery',{'callback_query_id':cb['id'],'text':'Недоступная кнопка напоминания'})
        return
    # Only the authenticated dispatcher verifies the original delivery receipt
    # and recipient. No finance role or selected screen is required.
    if cb.get('id'):deferred_call('answerCallbackQuery',{'callback_query_id':cb['id']})
    LOG.info('REMINDER delivery callback chat=%s msg=%s',cid,mid)
    return reminders.callback(__import__(__name__),cb)


@_in_owner_scope
def handle_callback(cb):
    """Dispatch direct navigation; legacy and context-dependent captions remain mapped."""
    user=(cb.get('from') or {}).get('id')
    msg=cb.get('message') or {}
    chat=msg.get('chat') or {}
    cid=chat.get('id')
    data=str(cb.get('data') or '')
    if data.startswith('rd:'):return handle_reminder_delivery_callback(cb)
    if cid is not None and user is not None and data.startswith('rem:'):
        if (cb.get('from') or {}).get('is_bot') or (data.startswith('rem:') and not can_manage(cid,user,chat.get('type') or ('group' if int(cid)<0 else 'private'))):
            deferred_call('answerCallbackQuery',{'callback_query_id':cb.get('id'),'text':'Недостаточно прав','show_alert':True});return
        deferred_call('answerCallbackQuery',{'callback_query_id':cb.get('id')})
        if data.startswith('rem:') and _expire_interface(cid,user,callback=True):return
        if data.startswith('rem:'):_cancel_edit(cid,user)
        if data.startswith('rem:'):STORE.touch_deadline(cid,user,'reminder')
        if data.startswith('rem:') and STORE.panel(cid).get('view_screen')!='reminder':
            return
        reminders.callback(__import__(__name__),cb);return
    if data=='dsp:home' and cid is not None and user is not None and can_manage(cid,user,chat.get('type') or ('group' if int(cid)<0 else 'private')):
        deferred_call('answerCallbackQuery',{'callback_query_id':cb.get('id')});_cancel_edit(cid,user);set_screen(cid,'business_modes');return
    if user is None or cid is None or (cb.get('from') or {}).get('is_bot') or not can_manage(cid,user,chat.get('type') or ('group' if int(cid)<0 else 'private')):
        deferred_call('answerCallbackQuery',{'callback_query_id':cb.get('id'),
                                         'text':'Недостаточно прав','show_alert':True})
        return
    data=str(cb.get('data') or '')
    if data.startswith(('n:','u:','o:','c:')):
        deferred_call('answerCallbackQuery',{'callback_query_id':cb.get('id')})
        panel=STORE.panel(cid)
        if msg.get('message_id')!=panel.get('message_id'):return
        if panel.get('web_menu_active'):
            if not STORE.leave_web_menu(cid,user,panel.get('web_menu_nonce','')):return
            render(cid,notice='Управление вернулось в Telegram. Выберите действие заново.',force_keyboard=True);return
        if _expire_interface(cid,user,callback=True):return
        if data.startswith('o:'):
            if panel.get('view_screen')!='operations' or not PANEL_UI.visible(STORE,cid,msg['message_id'],data,actual=msg.get('reply_markup'),strict=True):return
            if data=='o:confirm':confirm_selected_records(cid,user);return
            if data=='o:cancel':STORE.cancel_bulk(cid,user);render(cid,keyboard_only=True);return
            page=int(panel.get('operation_page') or 0)
            next_page=re.fullmatch(r'o:next:(\d+):(\d+)',data)
            prev_page=re.fullmatch(r'o:prev:(?:(\d+):)?(\d+)',data)
            if next_page and int(next_page.group(2))==page:
                STORE.update_panel(cid,operation_page=page+1,operation_anchor=int(next_page.group(1)));render(cid);return
            if prev_page and int(prev_page.group(2))==page and page>0:
                first=prev_page.group(1)
                anchor=STORE.previous_operation_anchor(cid,panel.get('view_date') or today(),panel.get('currency') or 'ARS',int(first),ui.operation_page_limit(panel,'operations'),bool(panel.get('operation_ascending'))) if first else None
                STORE.update_panel(cid,operation_page=(page-1 if anchor is not None or not first else 0),operation_anchor=anchor);render(cid);return
            match=re.fullmatch(r'o:([et]):([a-f0-9]{32}):(\d+)',data)
            if not match:return
            action,record_uid,revision=match.groups()
            if action=='t':
                _cancel_edit(cid,user,'🗑 0')
                toggle_record_selection(cid,user,record_uid,panel=panel,expected_revision=int(revision));return
            rec=STORE.transaction_by_uid(cid,record_uid)
            if not rec or rec['revision']!=int(revision) or rec['day_key']!=(panel.get('view_date') or today()) or rec['currency']!=(panel.get('currency') or 'ARS'):
                render(cid,notice='Запись изменена. Выберите её заново.');return
            _cancel_edit(cid,user,'✏️ Изменить запись')
            _send_edit_template(cid,rec,user_id=user);return
        if data.startswith('n:'):
            code=data[2:]
            if code not in reminders.DIRECT_LABELS or not PANEL_UI.visible(STORE,cid,msg.get('message_id'),data):return
            label=reminders.DIRECT_LABELS[code]
            _cancel_edit(cid,user,label)
            _direct_navigation(cid,user,code,panel)
            return
        if data.startswith('c:'):
            if not PANEL_UI.visible(STORE,cid,msg['message_id'],data,actual=msg.get('reply_markup'),strict=True):return
            label=data[2:]
        else:
            action=STORE.interface_action(cid,data[2:])
            if not action or not action.startswith('nav:'):return
            label=action[4:]
        _cancel_edit(cid,user,label);chat_type=chat.get('type') or ('group' if int(cid)<0 else 'private')
        if label==reminders.HOME:set_screen(cid,'business_modes')
        elif label==reminders.FINANCE:open_dashboard(cid,reset=True)
        elif label==reminders.REMINDERS:
            set_screen(cid,'reminder');reminders.message(__import__(__name__),{'chat':chat,'from':cb['from'],'message_id':msg['message_id'],'text':'/reminders'},open_menu=True)
        elif forwarding_handlers.is_forward_caption(label):
            if int(cid)==int(user) and forwarding_owner(user):forwarding_handlers.handle_forward_menu(__import__(__name__),cid,user,label)
        else:handle_menu(cid,user,label,chat_type=chat_type,already_canceled=True)
        return
    if data.startswith('f:'):
        _cancel_edit(cid,user)
        deferred_call('answerCallbackQuery',{'callback_query_id':cb.get('id'),
            'text':'Эта сборка принимает финансовые действия только с нижней клавиатуры.'})
        return
    deferred_call('answerCallbackQuery',{'callback_query_id':cb.get('id'),
                                    'text':'Теперь управление в нижнем меню'})
    cid=((cb.get('message') or {}).get('chat') or {}).get('id')
    if cid is not None:
        _cancel_edit(cid,user)
        STORE.clear_state(cid,user)
        open_dashboard(cid,reset=True,force_keyboard=True)


def handle_bot_membership(event):
    """Bot membership events discover a chat for the account that added it.

    Only service owner legacy action can auto-approve; ordinary account must
    explicitly /register or choose the group with an admin membership check.
    """
    chat=event.get('chat') or {};actor=event.get('from') or {}
    changed=event.get('new_chat_member') or {}
    if chat.get('type') not in ('group','supergroup','channel'):return False
    cid=chat.get('id')
    if cid is None:return False
    cid=int(cid);uid=int(actor.get('id') or 0)
    status=changed.get('status')
    active=status in ('member','administrator','creator') or (
        status=='restricted' and changed.get('is_member'))
    if chat['type']=='channel':
        rules=system_routes()
        changed=rules.catalog_seen(cid,chat.get('title') or str(cid),'channel',status='seen' if active else 'left')
        if not active:changed=rules.suspend(cid) or changed
        if changed:MEGA.mark_dirty()
        return True
    controlling=chat_owner(cid)
    rules=tenant_rules(controlling if controlling else uid) if (controlling or uid) else FWD
    if not active:
        if system_routes().catalog_seen(cid,chat.get('title') or str(cid),chat['type'],status='left'):
            MEGA.mark_dirty()
        if system_routes().suspend(cid):MEGA.mark_dirty()
        changed_meta=rules.observe(cid,chat.get('title') or str(cid),chat['type'],status='left',source='membership')
        changed_state=rules.suspend(cid) if controlling else False
        if changed_meta or changed_state:MEGA.mark_dirty()
        return True
    if system_routes().catalog_seen(cid,chat.get('title') or str(cid),chat['type']):
        MEGA.mark_dirty()
    # Keep legacy service-owner compatibility, while other accounts connect
    # independently after explicit membership verification.
    if system_owner(uid) and controlling in (None,uid):
        tenant_directory().claim(cid,uid,tenant_rules(uid))
        if tenant_rules(uid).remember(cid,chat.get('title') or str(cid),chat['type']):
            MEGA.mark_dirty()
        mini_group.publish(__import__(__name__),cid)
        return True
    if not controlling and uid:
        _background_group_claim(cid,uid,chat)
    elif controlling and not rules.registered(cid):
        # Bot was added back to a previously disabled group. Re-verify both
        # the bot and the actual tenant administrator before reactivation.
        _background_group_claim(cid,controlling,chat,force=True)
    if rules.observe(cid,chat.get('title') or str(cid),chat['type'],source='membership'):
        MEGA.mark_dirty()
    if controlling and rules.registered(cid):mini_group.publish(__import__(__name__),cid)
    return True

def handle_account_membership(event):
    """Suspend a group when its controlling administrator loses admin status.

    Telegram delivers these updates only when the bot is an administrator in
    the group and chat_member is included in webhook allowed_updates. No API
    lookup or database scan occurs on normal finance messages.
    """
    chat=event.get('chat') or {}
    cid=chat.get('id')
    if cid is None or chat.get('type') not in ('group','supergroup'):return False
    controlling=chat_owner(int(cid))
    member=event.get('new_chat_member') or {};target=member.get('user') or {}
    target_id=int(target.get('id') or 0);status=member.get('status')
    active=status in ('creator','administrator','member') or (status=='restricted' and member.get('is_member'))
    from tenant_auth import remember_group_member
    mini_group.invalidate_member(__import__(__name__),cid,target_id)
    if OWNER_ID and remember_group_member(system_routes(),cid,target,active=active):MEGA.mark_dirty()
    if not controlling:
        if not system_group_access(cid):return False
        controlling=OWNER_ID
    if target_id!=controlling:
        if status in ('left','kicked') or (status=='restricted' and not (event.get('new_chat_member') or {}).get('is_member')):
            from tenant_auth import group_role,set_group_role
            if group_role(tenant_directory(),cid,target_id) in ('admin','accountant','operator','viewer'):
                set_group_role(tenant_rules(controlling),cid,target_id,'');MEGA.mark_dirty();return True
        return False
    rules=tenant_rules(controlling)
    if status not in ('creator','administrator'):
        if system_owner(controlling) and system_group_access(cid):return True
        if rules.suspend(cid,'owner_not_admin'):
            MEGA.mark_dirty()
    else:
        # Admin regained; rules remain unchanged, but the group can be used.
        if rules.remember(cid,chat.get('title') or str(cid),chat['type']):
            MEGA.mark_dirty()
    return True


def handle_update(update):
    if 'callback_query' not in update:return _handle_update_context(update)
    trace={'started':time.perf_counter(),'opens':0,'connect_ms':0.0}
    token=SQL_TRACE.set(trace)
    try:return _handle_update_context(update)
    finally:
        SQL_TRACE.reset(token)
        elapsed=(time.perf_counter()-trace['started'])*1000
        fast_engine.record_callback(elapsed,trace['opens'],trace['connect_ms'])
        LOG.info('FAST callback total_ms=%.1f sqlite_opens=%s sqlite_connect_ms=%.1f',elapsed,trace['opens'],trace['connect_ms'])


def _handle_update_context(update):
    cb=update.get('callback_query') or {};msg=cb.get('message') or update.get('message') or update.get('edited_message') or {}
    cid=(msg.get('chat') or {}).get('id');uid=((cb or msg).get('from') or {}).get('id')
    context=None
    if str(cb.get('data') or '').startswith('rd:'):return _handle_update(update)
    if cid is not None and uid is not None and not ((cb or msg).get('from') or {}).get('is_bot') and can_manage(cid,uid,(msg.get('chat') or {}).get('type') or ('private' if cid>0 else 'group')):
        context=fast_engine.TIMEOUT_CONTEXT.set((cid,STORE.timers(cid)))
    try:return _handle_update(update)
    finally:
        if context is not None:fast_engine.TIMEOUT_CONTEXT.reset(context)


def mini_send_edit(cid,uid,rec):
    """Open the original UID/revision draft in the user's private Telegram chat."""
    if not mini_app.allowed(__import__(__name__),uid,cid):raise PermissionError('Нет доступа к записи')
    mini_app.authorize_action(mini_app.access_role(__import__(__name__),uid,cid),'telegram_edit',{})
    draft=ui.record_edit_draft(rec,target_chat_id=cid if cid<0 else None)
    # The state is per user, expires, and is tied to one specific record.
    STORE.set_state(uid,uid,'mini_record_change',catid=int(cid),record_uid=rec['uid'],
                    record_revision=rec['revision'],state_currency=rec['currency'],timer_key='edit')
    markup={'inline_keyboard':[[{'text':'📋 Скопировать запись','copy_text':{'text':draft}}]]} if len(draft.encode('utf-16-le'))//2<=256 else None
    payload={'chat_id':uid,'text':'✏️ Скопируйте запись целиком, исправьте сумму или описание и отправьте боту. Строку UID не меняйте.\n\n'+draft}
    if markup:payload['reply_markup']=markup
    else:
        safe_call('sendMessage',{'chat_id':uid,'text':'✏️ Скопируйте следующий текст целиком, исправьте сумму или описание и отправьте боту. Строку UID не меняйте.'})
        payload['text']=draft
    sent=safe_call('sendMessage',payload)
    if not isinstance(sent,dict) or not sent.get('message_id'):
        STORE.clear_state(uid,uid);raise RuntimeError('Не удалось отправить шаблон в Telegram')
    return {'notice':'Шаблон отправлен в личный Telegram. Скопируйте, измените и отправьте боту.'}


def _mini_consume_edit(uid,txt,mid):
    """Only an explicitly selected, current UID can be edited; never book a draft as money."""
    STORE.mark_control_input(uid,mid)
    try:
        state=STORE.state(uid,uid)
        if not state or state['action']!='mini_record_change':raise ValueError('Откройте запись в Mini App заново')
        deadline=STORE.state_deadline(uid,uid)
        if deadline and deadline<=time.time():raise ValueError('Время редактирования истекло')
        body=_edit_body(state,txt)
        if body is None:raise ValueError('Сохраните строку UID и текст записи')
        target=int(state['category_id'])
        if not mini_app.allowed(__import__(__name__),uid,target):raise ValueError('Нет доступа к записи')
        mini_app.authorize_action(mini_app.access_role(__import__(__name__),uid,target),'telegram_edit',{})
        if mini_app.restore_scope_busy(__import__(__name__),target):raise RuntimeError('Finance restore in progress; retry update')
        if not (rules:=chat_rules(target)) or effective_finance_mode(target,rules)=='off':raise ValueError('Финансы этого чата выключены')
        token=BUSINESS_SCOPE.set((STORE,target,STORE.finance_id(target)))
        try:
            rec=STORE.transaction_by_uid(target,state['record_uid'])
            if not rec or rec['revision']!=state['record_revision'] or rec['currency']!=state['state_currency']:raise ValueError('Запись уже изменилась. Откройте её заново')
            txs=_parse_edit_transaction(body,rec['currency'])
            if len(txs)!=1 or txs[0].currency!=rec['currency'] or txs[0].ambiguous:raise ValueError('Нужна одна однозначная сумма в исходной валюте')
            if not _finance_change(target,rec,txs[0],expected_revision=rec['revision']):raise ValueError('Запись уже изменилась')
        finally:BUSINESS_SCOPE.reset(token)
        STORE.clear_state(uid,uid)
        notice='✅ Запись изменена. Обновите Mini App.'
    except (ValueError,PermissionError,KeyError,TypeError) as exc:notice='⚠️ '+str(exc)[:200]
    deferred_call('sendMessage',{'chat_id':uid,'text':notice})


def mini_group_finance_allowed(cid,uid,kind):
    if kind=='private':return can_manage(cid,uid,kind)
    if kind not in ('group','supergroup'):return False
    if not mini_group.flag(__import__(__name__),cid,'telegram_input'):return False
    if can_manage(cid,uid,kind):return True
    from tenant_auth import group_role
    role=group_role(tenant_directory(),cid,uid)
    if role in ('viewer','blocked'):return False
    return role in ('admin','accountant','operator') or mini_group.flag(__import__(__name__),cid,'auto_operator')


def telegram_finance_policy(cid,uid,kind,msg,human):
    """Source accounting is independent of the presence of outgoing routes."""
    if _own_bot_post(msg):return None,'own_bot'
    if kind=='channel':return None,'channel'
    rules=chat_rules(cid)
    if not rules or not rules.registered(cid):return None,'group_not_connected'
    if cid<0 and cid in system_routes()._disabled():return None,'group_inactive'
    if human:
        if not _user_can_process(cid,uid,kind):return None,'group_not_connected'
        if not mini_group_finance_allowed(cid,uid,kind):return None,'telegram_input_or_role_disabled'
        return rules,'human'
    if kind not in ('group','supergroup'):return None,'nonhuman_private'
    sender=msg.get('from') or {};sender_chat=msg.get('sender_chat') or {}
    # Same-group anonymous administrators and external bot posts are opt-in.
    # Never treat a linked channel or our own generated receipts as input.
    if sender_chat:
        if sender_chat.get('id')!=cid:return None,'foreign_sender_chat'
    elif not (sender.get('is_bot') and type(uid) is int and uid>0):return None,'unknown_sender'
    if not mini_group.flag(__import__(__name__),cid,'telegram_input'):return None,'telegram_input_disabled'
    if not OWNER_ID or system_routes().get_setting(cid,'forward_bot_messages','0')!='1':return None,'bot_input_disabled'
    return rules,'bot_or_anonymous_enabled'


def _mini_telegram_input(msg):
    """Telegram is an input channel only. Never enter legacy menu/form state.

    Source ledger is committed before configured copies are queued. Telegram
    message identity is the durable deduplication key, including user forwards.
    """
    chat=msg.get('chat') or {};sender=msg.get('from') or {}
    cid=chat.get('id');mid=msg.get('message_id');uid=sender.get('id')
    if type(cid) is not int or type(mid) is not int:return
    kind=chat.get('type') or ('private' if cid>0 else 'group')
    if kind not in ('private','group','supergroup','channel'):return
    human=bool(type(uid) is int and uid>0 and not sender.get('is_bot') and not msg.get('sender_chat'))
    if kind=='private' and (not human or uid!=cid):return
    relayed=_telegram_relay_payload(msg)
    raw=str(msg.get('text') or msg.get('caption') or '').strip()
    cmd=raw.split(None,1)[0].split('@',1)[0].lower() if raw else ''
    if mini_app.restore_scope_busy(__import__(__name__),cid):
        # HTTP 503 makes Telegram retry, rather than losing an accepted update.
        raise RuntimeError('Finance restore in progress; retry update')
    if human and kind=='private':
        rules=tenant_rules(uid)
        if not rules.account_started() and rules.remember(uid,sender.get('first_name') or str(uid),'private'):MEGA.mark_dirty()
    if human or kind in ('group','supergroup','channel'):
        discovered=remember_for_system_owner(cid,chat,sender)
        if discovered and kind in ('group','supergroup'):
            owner=chat_owner(cid)
            # Discovery grants routing catalogue visibility, not finance access.
            # A confirmed Telegram administrator can connect an unclaimed group.
            if owner is None and OWNER_ID:_background_group_claim(cid,uid if human and system_owner(uid) else OWNER_ID,chat)
            elif owner and not tenant_rules(owner).legacy_registered(cid) and cid not in system_routes()._disabled():_background_group_claim(cid,owner,chat,force=True)
    if kind in ('group','supergroup') and OWNER_ID:
        from tenant_auth import remember_group_member
        people=([sender] if human else [])+list(msg.get('new_chat_members') or [])
        for person in people:
            if remember_group_member(system_routes(),cid,person):MEGA.mark_dirty()
        departed=msg.get('left_chat_member')
        if departed:handle_account_membership({'chat':chat,'new_chat_member':{'user':departed,'status':'left'}})
    if kind in ('group','supergroup') and msg.get('new_chat_title'):
        rules=chat_rules(cid)
        if rules and rules.registered(cid):
            if rules.remember(cid,str(msg['new_chat_title']),kind):MEGA.mark_dirty()
            mini_group.publish(__import__(__name__),cid)
        return
    # The owner may send the same archive as to the ordinary bot, or reply /restore.
    # Only the private system owner sees multi-chat previews; nothing is imported automatically.
    if human and kind=='private' and system_private(cid,uid):
        doc=msg.get('document') or {}
        if doc:
            try:restore.file_format(str(doc.get('file_name') or ''))
            except restore.RestoreError:pass
            else:
                STORE.mark_control_input(cid,mid)
                return restore_menu_action(cid,uid,'/restore',{'document':doc},kind)
        if not relayed:
            controls={'/restore':'/restore','/restore_confirm':'✅ Подтвердить восстановление','/restore_cancel':'❌ Отмена восстановления','/restore_all':'🌐 Весь архив'}
            target=controls.get(cmd)
            if cmd=='/restore_chat':
                choice=re.fullmatch(r'/restore_chat(?:@[A-Za-z0-9_]+)?\s+(-?\d+)',raw,re.I)
                if choice:target='📥 Чат '+choice.group(1)
            if target:
                STORE.mark_control_input(cid,mid)
                return restore_menu_action(cid,uid,target,msg.get('reply_to_message'),kind)
    if human and kind=='private' and not relayed and raw==mini_app.OPEN_LABEL:return mini_app.open_full(__import__(__name__),cid,uid)
    if human and not relayed and raw.startswith('/'):
        if kind=='private' and cmd in ('/start','/app','/help'):
            return mini_app.launch(__import__(__name__),cid,uid)
        if kind in ('group','supergroup') and cmd in ('/start','/register','/app','/help','/balance'):
            addressed=raw.split(None,1)[0].partition('@')[2]
            if addressed and addressed.lower()!=_bot_username().lower():return
            if cmd in ('/start','/register'):
                if _register_group_from_command(cid,uid,chat) and not mini_group.flag(__import__(__name__),cid,'publish'):
                    safe_call('sendMessage',{'chat_id':cid,'text':'Группа подключена. /app — открыть приложение.'})
            elif cmd=='/app':
                if not mini_app.access_role(__import__(__name__),uid,cid):
                    safe_call('sendMessage',{'chat_id':cid,'text':'Для доступа обратитесь к администратору группы. Подключение: /register.'})
                elif not mini_group.publish(__import__(__name__),cid,manual=True):
                    safe_call('sendMessage',{'chat_id':cid,'text':'Не удалось опубликовать кнопку. Проверьте настройки Mini App и права бота.'})
            elif cmd=='/balance':
                try:ok=mini_group.balance(__import__(__name__),cid,uid)
                except RuntimeError:ok=False
                if not ok:safe_call('sendMessage',{'chat_id':cid,'text':'Баланс доступен в приложении. /app'})
            else:safe_call('sendMessage',{'chat_id':cid,'text':'/app — приложение группы; /register — подключение администратором; /balance — баланс (если разрешён). Суммы можно отправлять прямо в чат.'})
        return
    if _edit_body_header_present(raw) or re.search(r'(?m)^✏️UID:',raw):
        # A forwarded/copy draft is not an instruction or a finance input.
        if human and kind=='private' and not relayed and _edit_body_header_present(raw):return _mini_consume_edit(uid,raw,mid)
        if human:STORE.mark_control_input(cid,mid)
        return
    control=not relayed and human and (_routing_control(raw) or raw in OWNER_SCOPE_BUTTONS)
    if control and kind=='private':
        LOG.info('FORWARD input src=%s msg=%s decision=private_control',cid,mid);return
    if not _content_payload_present(msg,raw):return
    rules,finance_reason=telegram_finance_policy(cid,uid,kind,msg,human)
    allowed=rules is not None
    mode=effective_finance_mode(cid,rules) if allowed else 'off'
    routes=unified_routes(cid) if OWNER_ID else []
    reason='routes_ready' if routes else 'no_effective_routes'
    if routes and not _mini_bot_route_allowed(cid,msg):routes=[];reason='bot_message_disabled'
    if human and kind in ('group','supergroup'):
        from tenant_auth import group_role
        if group_role(tenant_directory(),cid,uid) in ('viewer','blocked'):
            # A viewer cannot create financial copies, but normal forwarding is independent.
            routes=[{**r,'finance_enabled':0,'finance_mirror':0} for r in routes if r.get('normal_enabled')]
            if not routes:reason='viewer_finance_only'
    txs=parse_message_finance(cid,raw) if allowed and mode!='off' and not control else ()
    finance_routes=any(r.get('finance_enabled') or r.get('finance_mirror') for r in routes)
    route_txs=() if control or not finance_routes else txs or (parse_message_finance(cid,raw) if allowed else parse_financial_message(raw,allow_legacy=FINANCE_LEGACY_INPUT))
    issue=finance_input_issue(raw,txs or route_txs) if not control and ((allowed and mode!='off') or finance_routes) else None
    if issue:
        LOG.info('FINANCE input chat=%s msg=%s decision=needs_review',cid,mid)
        if human:finance_review(cid,mid,issue,txs or route_txs)
        txs=route_txs=()
    day=finance_day(msg);inserted=0
    if txs:
        if human and kind=='private' and not relayed:
            state=STORE.state(cid,uid)
            if state and state.get('action')=='mini_record_change':STORE.clear_state(cid,uid)
        finance_target=STORE.finance_id(cid);token=BUSINESS_SCOPE.set((STORE,cid,finance_target))
        try:inserted=store_message_finance(cid,f'tg:{cid}:{mid}',day,txs,mid)
        finally:BUSINESS_SCOPE.reset(token)
        if inserted:MEGA.mark_dirty(finance_target,'finance')
    if kind in ('group','supergroup'):
        decision=('recorded' if inserted else 'duplicate' if txs else 'mode_off' if allowed and mode=='off' else 'control' if control else 'no_amount' if allowed else finance_reason)
        LOG.info('FINANCE input chat=%s msg=%s decision=%s policy=%s mode=%s parsed=%s inserted=%s',cid,mid,decision,finance_reason,mode,len(txs),inserted)
    if routes:
        # Even when source accounting is off, enabled destination finance
        # routes still receive the parsed amount. No raw Telegram menu dispatch.
        engine=chat_engine(cid)
        LOG.info('FORWARD input src=%s msg=%s decision=%s routes=%s finance=%s',cid,mid,reason,len(routes),bool(route_txs))
        if engine:
            scheduled=engine.schedule(msg,route_txs,day,routes=routes)
            if not scheduled:LOG.info('FORWARD skipped src=%s msg=%s reason=no_matching_mode',cid,mid)
        else:LOG.warning('FORWARD skipped src=%s msg=%s reason=no_engine',cid,mid)
    else:
        LOG.info('FORWARD input src=%s msg=%s decision=%s routes=0',cid,mid,reason)
    if inserted and mode in ('visible','compact') and (kind=='private' or (kind in ('group','supergroup') and mini_group.flag(__import__(__name__),cid,'receipt'))):
        # A concise receipt, not a second UI or a keyboard; keep source intact.
        t=txs[0];n=abs(t.amount_minor);amount=f'{n//100:,}'.replace(',',' ')+(f'.{n%100:02d}' if n%100 else '')
        sign='+' if t.amount_minor>0 else '−' if t.amount_minor<0 else ''
        text=f'✓ Записано: {sign}{amount} {t.currency}'
        if mode=='visible' and t.note:text+=' · '+t.note[:180]
        deferred_call('sendMessage',{'chat_id':cid,'text':text})


def _handle_update(update):
    if 'my_chat_member' in update:return handle_bot_membership(update['my_chat_member'])
    if 'chat_member' in update:return handle_account_membership(update['chat_member'])
    cb=update.get('callback_query')
    if cb:
        if str(cb.get('data') or '').startswith('rd:'):return handle_reminder_delivery_callback(cb)
        if cb.get('id'):safe_call('answerCallbackQuery',{'callback_query_id':cb['id'],'text':'Откройте Mini App'})
        return
    msg=update.get('message') or update.get('channel_post')
    if msg and 'users_shared' in msg:return mini_app.receive_member_pick(__import__(__name__),msg)
    if msg and 'web_app_data' in msg:
        sender=msg.get('from') or {};cid=(msg.get('chat') or {}).get('id')
        if type(cid) is int and cid>0 and cid==sender.get('id') and not sender.get('is_bot') and (msg.get('chat') or {}).get('type')=='private' and (msg.get('web_app_data') or {}).get('data')=='mini_open':return mini_app.launch(__import__(__name__),cid,cid)
        return
    if msg:return _mini_telegram_input(msg)
    edited=update.get('edited_message') or update.get('edited_channel_post')
    if edited:return _in_owner_scope(handle_edited_message)(edited)


def _drop_rapid_webhook_button(update):
    """Prevent queued repeated button taps at the webhook edge, without waiting.

    No global lock, no SQL/MEGA calls. Ordinary text/finance is never blocked.
    Back-to-back navigation from the same account is skipped for 250ms; exact
    repeated action is skipped for 900ms. Other users/chats remain independent.
    """
    msg=update.get('message') or {}
    cb=update.get('callback_query') or {}
    if cb:
        data=str(cb.get('data') or '')
        if not data.startswith('f:'):return False
        sender=(cb.get('from') or {}).get('id')
        chat_id=((cb.get('message') or {}).get('chat') or {}).get('id')
        label='callback:'+data
    else:
        label=(msg.get('text') or '').strip()
        if not label:return False
        # Mini App has no numeric Telegram keyboard; each amount is a new operation.
        if re.fullmatch(r'[+−–-]?\s*\d+(?:[.,]\d+)*',label):return False
        sender=(msg.get('from') or {}).get('id')
        chat_id=(msg.get('chat') or {}).get('id')
        if not sender or chat_id is None:return False
        recognized=(_routing_control(label) or forwarding_handlers.is_forward_caption(label))
        if not recognized and label in ('0','1','2','3','4','5','6','7','8','9','⌫'):
            try:recognized=STORE.panel(chat_id).get('view_screen')=='peer_interval'
            except Exception:recognized=False
        # Plain day-number keys have no prefix. Only treat as buttons while
        # calendar/interval is the selected screen, never for ordinary finance.
        if not recognized and re.fullmatch(r'(?:✅)?\d{1,2}',label):
            try:recognized=STORE.panel(chat_id).get('view_screen')=='calendar'
            except Exception:recognized=False
        if not recognized:return False
    if not sender or chat_id is None:return False
    return _menu_button_debounced(chat_id,sender,label,callback=bool(cb))


def _boot_diagnostic(update):
    """Owner-only direct status/memory, no database or normal business router."""
    msg=update.get('message') or {};sender=msg.get('from') or {};chat=msg.get('chat') or {}
    if not OWNER_ID or sender.get('id')!=OWNER_ID or chat.get('id')!=OWNER_ID or chat.get('type')!='private' or sender.get('is_bot') or msg.get('forward_origin') or msg.get('forward_date') or msg.get('via_bot'):
        return False
    label=(msg.get('text') or '').strip()
    if label not in ('/start','/status','/memory','🧠 Память','🔄 Обновить память','🔄 Статус восстановления','⚙️ Настройки','⬅️ Настройки'):return False
    status=dict(BOOT_RECOVERY_STATUS)
    if label in ('/memory','🧠 Память','🔄 Обновить память'):
        text=render_memory.view(MEGA.transport,cache_counts={"Панели чатов":len(PANEL_UI.states),"Контексты владельцев":len(_TENANT_CONTEXTS),"Сессии Google":len(google_auto.SESSIONS)+len(google_auto.ALL_SESSIONS)+len(google_technical.SESSIONS),"Кэш папок MEGA":len(MEGA.browser_cache)})
    else:
        client=MEGA._rc.status() if MEGA._rc and MEGA.transport=='megacmd' else {}
        text=(f'⏳ <b>Mini_app 2.7.114 — восстановление</b>\nТранспорт: {escape(MEGA.transport)}\n'
              f'Состояние: {escape(str(status["state"]))}\nЭтап MEGAcmd: {escape(str(client.get("stage","—")))}\n'
              f'Время этапа: {client.get("stage_elapsed_s",0)} с\nПопыток входа: {client.get("login_attempts",0)}\n'
              f'Причина: {escape(str(status["reason"] or "—"))}\nФинансовые изменения пока не принимаются.\n'
              'Диагностика доступна без SQLite.')
    TG.call('sendMessage',{'chat_id':OWNER_ID,'text':text,'parse_mode':'HTML',
            'reply_markup':{'remove_keyboard':True}},timeout=5)
    return True


class Handler(BaseHTTPRequestHandler):
    def do_HEAD(self):
        self._health(False)

    def do_GET(self):
        self._health(True)

    def _health(self,with_body):
        if self.path not in {'/health','/','/keepalive'}:
            self.send_error(404);return
        body=json.dumps({'ok':True,'service':'pereprava-finance','version':'2.7.114','edition':BUILD_NAME,
                         'callback_performance':fast_engine.callback_stats(),'google_performance':google_menu.gs.latency_stats(),'restore_ready':BOOT_READY.is_set(),'mega_ready':bool(MEGA.enabled and BOOT_RECOVERY_STATUS['state']=='ready' and MEGA._worker and MEGA._worker.is_alive()),'mega_last_confirmed':int(max(MEGA.last_critical_ok,MEGA.last_full_uploaded)),'mega_last_error':bool(MEGA.last_snapshot_error or MEGA.setup_problem),'mega_restore_snapshot_pending':bool(MEGA.pending_restore()),'mega_setup_problem':MEGA.setup_problem,'recovery_state':BOOT_RECOVERY_STATUS['state'],
                         'recovery_attempt':BOOT_RECOVERY_STATUS['attempt'],'recovery_reason':BOOT_RECOVERY_STATUS['reason'],
                         'recovery_retry_seconds':BOOT_RECOVERY_STATUS['retry_seconds'],
                         'mega_boot_fallback_reason':MEGA.boot_fallback_reason,
                         'mega_transport_requested':MEGA.requested_transport,'mega_transport':MEGA.transport,'mega_rcd':MEGA._rc.status() if MEGA._rc and MEGA.transport=='rcd' else None,'mega_cmd':MEGA._rc.status() if MEGA._rc and MEGA.transport=='megacmd' else None}).encode()
        self.send_response(200)
        self.send_header('Content-Type','application/json')
        self.send_header('Content-Length',str(len(body)))
        self.end_headers()
        if with_body:self.wfile.write(body)

    def do_POST(self):
        if self.path=='/v1/telegram':return reminders.serve(self,__import__(__name__))
        if self.path=='/v1/reminder-backup':return reminders.serve_backup(self,__import__(__name__))
        if self.path!='/webhook' or self.headers.get('X-Telegram-Bot-Api-Secret-Token')!=WEBHOOK_SECRET or not WEBHOOK_SECRET:
            self.send_error(403);return
        try:n=int(self.headers.get('Content-Length','0'))
        except ValueError:self.send_error(400);return
        if not (0<n<=200_000):
            if not BOOT_READY.is_set():
                self.send_response(503);self.send_header('Content-Length','0');self.end_headers();return
            self.send_error(413);return
        try:
            update=fast_engine.json_loads(self.rfile.read(n))
            if not BOOT_READY.is_set():
                if not _boot_diagnostic(update):
                    self.send_response(503);self.send_header('Content-Length','0');self.end_headers();return
                self.send_response(200);self.send_header('Content-Length','2');self.end_headers();self.wfile.write(b'OK');return
            handle_update(update)
        except Exception as exc:
            LOG.exception('Webhook error: %s',exc)
            self.send_response(503);self.send_header('Content-Length','0');self.end_headers();return
        self.send_response(200);self.send_header('Content-Length','2');self.end_headers();self.wfile.write(b'OK')

    def log_message(self,format,*args):LOG.debug(format,*args)



def _on_mega_snapshot_result(uploaded,error):
    if not OWNER_ID:return
    try:
        screen=STORE.panel(OWNER_ID).get('view_screen')
        if screen not in ('mega_home','mega_list'):return
        notice=('✅ MEGA: подтверждена загрузка '+str(uploaded)+' файлов SQLite.'
                if uploaded else '❌ MEGA: загрузка не завершена ('+str(error)[:80]+').')
        if uploaded and screen=='mega_list':
            _refresh_mega_browser(OWNER_ID)
        else:
            render(OWNER_ID,force_keyboard=True,notice=notice)
    except Exception:
        LOG.exception('Could not refresh MEGA status after upload')

MEGA.on_snapshot_result=_on_mega_snapshot_result

EDITION_DESCRIPTION='Mini App Only'

# One owner-only READY notification per process, independent of SQLite / MEGA / UI.
_OWNER_READY_SENT=False

def notify_owner_ready_once():
    """Telegram notification like the large bot's BOOT/READY; never hold up HTTP or finance."""
    global _OWNER_READY_SENT
    if _OWNER_READY_SENT or not OWNER_ID or not BOT_TOKEN:
        return False
    now=datetime.now(TZ).strftime('%Y-%m-%d %H:%M:%S %Z')
    commit=escape((os.getenv('RENDER_GIT_COMMIT') or '').strip()[:12] or '—')
    notice=(f'✅ <b>Бот запущен</b>\n'
            f'🤖 {BUILD_NAME} · Mini_app 2.7.114\n'
            f'🧩 Интерфейс: {EDITION_DESCRIPTION}\n'
            f'🌐 Webhook: зарегистрирован\n'
            f'🕒 Старт: {now}\n'
            f'📦 Render commit: {commit}\n'
            f'💰 SQLite: локальная построчная база каждого чата\n'
            f"☁️ MEGA: {escape(BOOT_RECOVERY_STATUS['state'])}\n"
            f"Причина: {escape(BOOT_RECOVERY_STATUS['reason'] or '—')}\n"
            f"Снимок после восстановления: {'ожидает MEGA' if MEGA.pending_restore() else 'нет ожидающей заявки'}\n"
            f'/start')
    # A failed Telegram request may be retried, but a successful notification is sent only once.
    for n in range(3):
        try:
            TG.call('sendMessage',{'chat_id':OWNER_ID,'text':notice,'parse_mode':'HTML'},timeout=5)
            _OWNER_READY_SENT=True
            LOG.info('Owner READY notification delivered (%s)',BUILD_NAME)
            return True
        except Exception as exc:
            LOG.warning('Owner READY notification attempt %s failed: %s',n+1,str(exc)[:200])
            if n<2:time.sleep(2)
    return False

def register_webhook():
    if not PUBLIC_URL or not WEBHOOK_SECRET or not BOT_TOKEN:
        LOG.error('Missing PUBLIC_URL, WEBHOOK_SECRET or BOT_TOKEN; webhook not registered')
        return
    # Register before restoration so read-only owner commands are available.
    attempt=0
    while not WEBHOOK_REGISTERED.is_set():
        try:
            TG.call('setWebhook',{'url':PUBLIC_URL+'/webhook','secret_token':WEBHOOK_SECRET,
                'allowed_updates':['message','edited_message','channel_post','edited_channel_post','callback_query','my_chat_member','chat_member'],'drop_pending_updates':False},timeout=8)
            WEBHOOK_REGISTERED.set()
            LOG.info('Webhook registered; startup diagnostic route available')
            break
        except Exception as exc:
            attempt+=1
            LOG.warning('Webhook registration failed attempt=%d',attempt)
            time.sleep(min(60,3*attempt))
    address=mini_app.url(__import__(__name__))
    if address:
        try:TG.call('setChatMenuButton',{'menu_button':{'type':'web_app','text':'Открыть приложение','web_app':{'url':address}}})
        except Exception:LOG.exception('Mini App menu registration failed')
    BOOT_READY.wait()
    threading.Thread(target=notify_owner_ready_once,daemon=True,name='owner-ready').start()
    threading.Thread(target=_bot_username,daemon=True,name='username-cache').start()


def _recovery_bootstrap():
    """Bounded recovery; launch even when MEGA is absent or unreachable."""
    BOOT_RECOVERY_STATUS.update(state='restoring',retry_seconds=0)
    try:
        BOOT_RECOVERY_STATUS['attempt']=1
        result=mini_recovery.recover(MEGA)
        if result['state']=='degraded' and result.get('reason') in ('MEGA_BOOT_TIMEOUT','MEGA_RESTORE_NETWORK','MEGA_RESTORE_NETWORK_OR_TIMEOUT','MEGA_RESTORE_TIMEOUT','MEGA_RESTORE_TIMEOUTEXPIRED','RCD_START_FAILED') and not MEGA.pending_restore():
            LOG.warning('MEGA cold restore retry before admitting business requests: %s',result['reason'])
            BOOT_RECOVERY_STATUS.update(attempt=2,reason=result['reason'])
            result=mini_recovery.recover(MEGA,timeout=120)
    except Exception as exc:
        result={'state':'degraded','reason':type(exc).__name__}
    LOG.info('Mini App startup recovery: %s',result)
    if result['state']!='ready':
        MEGA.setup_problem=result.get('reason','MEGA_UNVERIFIED')
        LOG.warning('Mini App local-only startup; unverified cloud backups not written')
    try:legacy_rules().refresh_historical()
    except Exception:LOG.exception('Local catalogue refresh failed')
    BOOT_RECOVERY_STATUS.update(state=result['state'],reason=result.get('reason',''),retry_seconds=0)
    BOOT_READY.set()
    if result['state']=='degraded' and MEGA.pending_restore():mini_recovery.start_reconnect(__import__(__name__))
    # Do not publish incomplete/empty cloud projections after failed cold restore.
    if result['state'] in ('ready','local_only'):
        try:google_auto.start(__import__(__name__))
        except Exception as exc:LOG.warning('Google live scheduler start failed: %s',type(exc).__name__)
        try:google_technical.start(__import__(__name__))
        except Exception as exc:LOG.warning('Google technical start failed: %s',type(exc).__name__)
    try:PEER.start()
    except Exception:LOG.exception('Peer startup failed')
    threading.Thread(target=FWD_ENGINE.recover_queued,daemon=True,name='forward-recover-queued').start()


def main():
    if not BOT_TOKEN or not WEBHOOK_SECRET:
        LOG.warning('BOT_TOKEN / WEBHOOK_SECRET not configured; /health still enabled')
    if os.getenv('GOOGLE_SERVICE_ACCOUNT_JSON') or os.getenv('GOOGLE_SHEETS_SPREADSHEET_ID'):
        LOG.info('Google Excel reports and incremental projections configured; SQLite remains the ledger; no Google recovery/import')
    if not OWNER_ID:LOG.warning('OWNER_ID missing: shared routing controls are disabled')
    LOG.info('Multi-user isolated finance, shared system co-owner authorization enabled; group finance members=%s',ALLOW_GROUP_FINANCE)
    def startup():
        threading.Thread(target=register_webhook,daemon=True,name='webhook-registration').start()
        threading.Thread(target=_recovery_bootstrap,daemon=True,name='mega-restore').start()
        if reminders.configured():threading.Thread(target=reminders.keepalive_loop,daemon=True,name='reminder-keepalive').start()
    fast_engine.run(fast_engine.serve(__import__('sys').modules[__name__],startup))

if __name__=='__main__':main()
