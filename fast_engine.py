"""Shared async Telegram transport and HTTP ingress; synchronous business API stays intact."""
import asyncio
import io
import logging
import time
import os
import json
from collections import deque
from math import ceil
from contextvars import ContextVar, copy_context
import threading
from concurrent.futures import ThreadPoolExecutor

LOG=logging.getLogger('finance23')

CALLBACK_SAMPLES=deque(maxlen=512)

def record_callback(ms,opens,connect_ms):
    CALLBACK_SAMPLES.append((float(ms),int(opens),float(connect_ms)))

def callback_stats():
    samples=CALLBACK_SAMPLES.copy()
    n=len(samples)
    if not n:return {'samples':0,'avg_ms':0,'max_ms':0,'p95_ms':0,'avg_sqlite_opens':0,'avg_connect_ms':0}
    times=sorted(x[0] for x in samples)
    return {'samples':n,'avg_ms':round(sum(times)/n,1),'max_ms':round(times[-1],1),
            'p95_ms':round(times[ceil(.95*n)-1],1),'avg_sqlite_opens':round(sum(x[1] for x in samples)/n,1),
            'avg_connect_ms':round(sum(x[2] for x in samples)/n,1)}


# UI drafts can be disabled (0); technical timeouts have safe positive minima.
TIMER_SPECS={
    'edit':('Редактирование записи',120,0,3600),
    'bulk':('Выбор галочек',180,0,3600),
    'bulk_confirm':('Подтверждение массового удаления',30,0,3600),
    'single_confirm':('Подтверждение удаления записи',30,0,3600),
    'category':('Редактирование статьи',180,0,3600),
    'reserve':('Ввод резерва',120,0,3600),
    'dates':('Ввод даты или периода',120,0,3600),
    'forward':('Настройка пересылки',180,0,3600),
    'reminder':('Настройка напоминания',300,0,3600),
    'restore':('Подтверждение восстановления',1200,30,7200),
    'ack':('Ответ на кнопку Telegram',3,1,15),
    'render':('Отрисовка Telegram',8,2,30),
    'sqlite':('Ожидание SQLite',1,1,10),
    'reminder_request':('Запрос напоминалки',8,2,30),
    'peer_check':('Проверка второго сервера',5,2,30),
}
TIMEOUT_CONTEXT=ContextVar('chat_timeouts',default=None)

def timer_kind(action):
    if action in ('record_selected','record_change','remote_record_change'):return 'edit'
    if action=='bulk_confirm':return 'bulk_confirm'
    if action=='record_date' or action.startswith('report_') or action.startswith('google_period'):return 'dates'
    if action.startswith(('category_','new_','edit_')) or action in ('assign_category',):return 'category'
    if action.startswith('reserve_'):return 'reserve'
    if action.startswith('forward_'):return 'forward'
    return None

def normalize_timer(key,value):
    _,default,lo,hi=TIMER_SPECS[key]
    try:value=int(value)
    except (ValueError,TypeError,OverflowError):return default
    return value if lo<=value<=hi else default


def request_timeout(key,cid=None,default=None):
    context=TIMEOUT_CONTEXT.get()
    if context and (cid is None or str(cid)==str(context[0])):return normalize_timer(key,context[1].get(key,TIMER_SPECS[key][1]))
    return TIMER_SPECS[key][1] if default is None else default

def telegram_timeout(method,params,default):
    if method=='answerCallbackQuery':return request_timeout('ack',default=3)
    if method in ('editMessageText','editMessageReplyMarkup','deleteMessage','sendMessage'):
        return request_timeout('render',(params or {}).get('chat_id'),default)
    return default

def json_dumps(value):
    try:import orjson
    except ImportError:return json.dumps(value,ensure_ascii=False,separators=(',',':'))
    return orjson.dumps(value).decode('utf-8')

def json_loads(value):
    try:import orjson
    except ImportError:return json.loads(value)
    return orjson.loads(value)

def run(coroutine):
    try:import uvloop
    except ImportError:return asyncio.run(coroutine)
    return uvloop.run(coroutine)


class Transport:
    def __init__(self,loop,session):
        self.loop,self.session=loop,session

    async def request(self,url,params,timeout):
        from aiohttp import ClientTimeout
        started=time.perf_counter()
        method=url.rsplit('/',1)[-1]
        try:
            async with self.session.post(url,json=params or {},timeout=ClientTimeout(total=timeout),allow_redirects=False) as response:
                return await response.json(content_type=None,loads=json_loads)
        finally:
            LOG.info('FAST telegram method=%s ms=%.1f',method,(time.perf_counter()-started)*1000)

    def call(self,url,params,timeout):
        future=asyncio.run_coroutine_threadsafe(self.request(url,params,timeout),self.loop)
        try:return future.result(timeout=timeout+1)
        except BaseException:
            future.cancel()
            raise

    def later(self,seconds,callback):
        # One-shot UI cleanup, not a business scheduler or a timer thread.
        def install():
            def fire():
                async def work():
                    try:await asyncio.to_thread(callback)
                    except Exception:LOG.exception('FAST UI expiry cleanup failed')
                asyncio.create_task(work())
            self.loop.call_later(max(0,seconds),fire)
        self.loop.call_soon_threadsafe(install)

    def defer(self,url,params,timeout,on_done=None):
        async def run():
            ok=False
            try:
                out=await self.request(url,params,timeout)
                ok=bool(out.get('ok') or (url.endswith('/deleteMessage') and out.get('error_code')==400 and 'message to delete not found' in str(out.get('description','')).lower()))
                if not ok:
                    LOG.warning('FAST background Telegram method=%s code=%s',url.rsplit('/',1)[-1],out.get('error_code'))
            except Exception as exc:
                LOG.warning('FAST background Telegram method=%s failure=%s',url.rsplit('/',1)[-1],type(exc).__name__)
            finally:
                if on_done is not None:
                    try:await asyncio.to_thread(on_done,ok)
                    except Exception:LOG.exception('FAST UI cleanup acknowledgement failed')
        asyncio.run_coroutine_threadsafe(run(),self.loop)


class HeavyBusy(RuntimeError):
    pass


class DirectHeavy:
    """Bounded direct threads for slow I/O. No executor queue or business lock."""
    def __init__(self, limit=2):
        self.limit=limit
        self.active=0

    async def run(self, fn, *args):
        if self.active>=self.limit:raise HeavyBusy('HEAVY_CAPACITY')
        loop=asyncio.get_running_loop()
        result=loop.create_future()
        result.add_done_callback(lambda f: f.exception() if not f.cancelled() else None)
        ctx=copy_context()
        self.active+=1
        def finish(value, error):
            self.active-=1
            if error is None:result.set_result(value)
            else:result.set_exception(error)
        def work():
            try:value=ctx.run(fn,*args)
            except Exception as exc:loop.call_soon_threadsafe(finish,None,exc)
            else:loop.call_soon_threadsafe(finish,value,None)
        try:threading.Thread(target=work,daemon=True,name='direct-heavy-io').start()
        except BaseException:
            self.active-=1
            raise
        return await asyncio.shield(result)


def heavy_request(path,body):
    if path=='/v1/reminder-backup':return True
    if path!='/webhook':return False
    try:
        update=json_loads(body)
        msg=update.get('message') or update.get('channel_post') or {}
        text=str(msg.get('text') or '').strip()
        first=text.split(maxsplit=1)[0].split('@',1)[0] if text else ''
        return first in ('/export','/export_csv') or text=='📤 Экспорт'
    except (ValueError,TypeError,AttributeError):return False


class RequestAdapter:
    """Reuse the existing validated sync routes with async body/response I/O."""
    def __init__(self,request,body,handler):
        self.path=request.path_qs
        self.headers=request.headers
        self.rfile=io.BytesIO(body)
        self.wfile=io.BytesIO()
        self.status=500
        self.response_headers={}
        self.handler=handler

    def send_response(self,status):self.status=status
    def send_header(self,key,value):self.response_headers[key]=value
    def end_headers(self):pass
    def send_error(self,status):self.status=status
    def _health(self,with_body):return self.handler._health(self,with_body)


async def serve(bot,startup):
    from aiohttp import ClientSession, TCPConnector, web
    loop=asyncio.get_running_loop()
    # Bound worker resources for 512 MiB container; no application task queue.
    workers=max(4,min(32,int(os.getenv('FAST_WORKERS','16'))))
    loop.set_default_executor(ThreadPoolExecutor(max_workers=workers,thread_name_prefix='mini-http'))
    async with ClientSession(connector=TCPConnector(keepalive_timeout=45,ttl_dns_cache=300,limit=64,limit_per_host=64),json_serialize=json_dumps,trust_env=False) as session:
        transport=Transport(loop,session)
        bot.TG.transport=transport
        heavy=DirectHeavy()
        async def dispatch(request):
            if request.path in ('/mini','/mini/app.js','/mini/api','/mini/upload'):
                import mini_app
                return await mini_app.dispatch(bot,request,heavy=heavy)
            # Reject unauthorized callers before allocating request bodies.
            path=request.path_qs
            if request.method=='POST':
                if path=='/webhook':
                    if not bot.WEBHOOK_SECRET or request.headers.get('X-Telegram-Bot-Api-Secret-Token')!=bot.WEBHOOK_SECRET:return web.Response(status=403)
                elif path in ('/v1/telegram','/v1/reminder-backup'):
                    import hmac
                    if not bot.reminders.KEY or not hmac.compare_digest(request.headers.get('Authorization',''),'Bearer '+bot.reminders.KEY) or request.headers.get('X-Module')!='reminders':return web.Response(status=403)
                else:return web.Response(status=403)
                limit=17*1024*1024 if path=='/v1/reminder-backup' else 200000
                if request.content_length is None or not 0<request.content_length<=limit:
                    return web.Response(status=503 if path=='/webhook' and not bot.BOOT_READY.is_set() else 413)
                body=await request.read()
            else:body=b''
            handler=RequestAdapter(request,body,bot.Handler)
            fn={'POST':bot.Handler.do_POST,'GET':bot.Handler.do_GET,'HEAD':bot.Handler.do_HEAD}.get(request.method)
            if fn is None:return web.Response(status=405)
            started=time.perf_counter()
            # No early acknowledgement of uncommitted financial updates.
            try:
                if heavy_request(request.path,body):await heavy.run(fn,handler)
                else:await asyncio.to_thread(fn,handler)
            except HeavyBusy:return web.Response(status=503,headers={'Retry-After':'3'})
            LOG.info('FAST http path=%s status=%d ms=%.1f',request.path,handler.status,(time.perf_counter()-started)*1000)
            return web.Response(status=handler.status,body=handler.wfile.getvalue(),headers=handler.response_headers)
        app=web.Application(client_max_size=17*1024*1024+1)
        app.router.add_route('*','/{tail:.*}',dispatch)
        runner=web.AppRunner(app,access_log=None)
        await runner.setup()
        site=web.TCPSite(runner,'0.0.0.0',bot.PORT)
        await site.start()
        startup()
        LOG.info('Pereprava Finance 2.7.83 FAST ENGINE aiohttp port=%s',bot.PORT)
        try:await asyncio.Event().wait()
        finally:await runner.cleanup()
