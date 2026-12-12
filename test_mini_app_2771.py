import unittest, tempfile, time, json, hmac, hashlib, os
from urllib.parse import urlencode
from unittest.mock import patch
from types import SimpleNamespace
from storage import Storage
from finance_parser import Transaction
import mini_app, bot, ui
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from test_panel_2722 import TG
from panel_ui import PanelUI

TOKEN='test-token-not-real'
UID=1234

def sign(uid=UID,stamp=None,token=TOKEN,**extras):
    fields={'auth_date':str(int(time.time()) if stamp is None else stamp),'user':json.dumps({'id':uid}),'query_id':'test',**extras}
    check='\n'.join(k+'='+v for k,v in sorted(fields.items()))
    fields['hash']=hmac.new(hmac.digest(b'WebAppData',token.encode(),'sha256'),check.encode(),hashlib.sha256).hexdigest()
    return urlencode(fields)

class Auth(unittest.TestCase):
    def test_valid_hash(self):self.assertEqual(mini_app.authenticate(sign(),TOKEN),UID)
    def test_tamper(self):
        with self.assertRaises(PermissionError):mini_app.authenticate(sign().replace('1234','4321'),TOKEN)
    def test_expired_or_future(self):
        for stamp in (int(time.time())-3601,int(time.time())+60):
            with self.assertRaises(PermissionError):mini_app.authenticate(sign(stamp=stamp),TOKEN)
    def test_wrong_token_duplicate_or_missing(self):
        for raw in (sign(token='other'),sign()+'&user=x','',sign()+'&auth_date=1'):
            with self.assertRaises(PermissionError):mini_app.authenticate(raw,TOKEN)
    def test_bad_url(self):
        with patch.dict(os.environ,{'MINI_APP_ENABLED':'1'}):
            for u in ('http://example.com','https://x@y','https://example.com/abc','https://example.com?x=1'):
                self.assertEqual(mini_app.url(SimpleNamespace(PUBLIC_URL=u)),'')

class Data(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup);self.s=Storage(tmp.name)
        self.s.add_transactions(UID,'test','2026-12-07',[Transaction(-123456,'ARS','<script>test</script>',False)],1)
        self.s.add_transactions(4321,'foreign','2026-12-07',[Transaction(987,'ARS','secret',False)],1)
        rules=SimpleNamespace(account_started=lambda:True,known_chats=lambda:[{'chat_id':-123,'title':'Моя группа','chat_type':'group'},{'chat_id':-456,'title':'Чужая группа','chat_type':'group'},{'chat_id':4321,'title':'Чужой чат','chat_type':'private'}])
        self.bot=SimpleNamespace(STORE=self.s,chat_rules=lambda cid:SimpleNamespace(finance_mode=lambda cid:'visible'),tenant_rules=lambda uid:rules,can_manage=lambda cid,uid,typ:cid==-123 and uid==UID,today=lambda:'2026-12-07',RESTORE_BUSY=set(),OWNER_ID=0)
    def test_scope(self):
        self.assertEqual([x['id'] for x in mini_app.data(self.bot,UID,{'action':'chats'})['chats']],[str(UID),'-123'])
        for cid in (4321,-456):
            with self.assertRaises(PermissionError):mini_app.data(self.bot,UID,{'action':'day','chat':cid})
    def test_snapshot_exact_and_bounded(self):
        from unittest.mock import patch
        with patch.object(self.s,'connect',wraps=self.s.connect) as c:
            d=mini_app.data(self.bot,UID,{'action':'day'});self.assertEqual(c.call_count,1)
        self.assertEqual(d['summary'],{k:str(v) for k,v in self.s.summary(UID,'2026-12-07','ARS').items()})
        self.assertEqual(d['rows'][0]['amount'],'-123456');self.assertEqual(d['rows'][0]['category'],'Без статьи');self.assertEqual(d['count'],1)
        self.assertEqual(d['rows'][0]['number'],self.s.entries(UID,'2026-12-07','ARS')[0][0]['month_number'])
        self.assertEqual(d['rows'][0]['note'],'<script>test</script>')
        for i in range(35):self.s.add_transactions(UID,f'test{i}','2026-12-07',[Transaction(100,'ARS','x',False)],i+2)
        d=mini_app.data(self.bot,UID,{'action':'day'});self.assertEqual(len(d['rows']),30);self.assertTrue(d['more'])
        d=mini_app.data(self.bot,UID,{'action':'day','page':1});self.assertEqual(len(d['rows']),6);self.assertFalse(d['more'])
    def test_no_mutation(self):
        with self.assertRaises(ValueError):mini_app.data(self.bot,UID,{'action':'delete','uid':'x'})
        self.assertEqual(self.s.day_operation_count(UID,'2026-12-07','ARS'),1)
    def test_restore(self):
        self.bot.RESTORE_BUSY.add(UID)
        with self.assertRaises(RuntimeError):mini_app.data(self.bot,UID,{'action':'day'})
    def test_not_registered(self):
        self.bot.tenant_rules=lambda uid:SimpleNamespace(account_started=lambda:False)
        with self.assertRaises(PermissionError):mini_app.data(self.bot,UID,{'action':'chats'})

class Mode(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup);self.s=Storage(tmp.name);self.tg=TG()
        for n,v in [('STORE',self.s),('TG',self.tg),('PANEL_UI',PanelUI()),('PUBLIC_URL','https://example.com')]:
            p=patch.object(bot,n,v);p.start();self.addCleanup(p.stop)
        p=patch.dict(os.environ,{'MINI_APP_ENABLED':'1'});p.start();self.addCleanup(p.stop)
    def test_menu_and_fallback(self):
        self.s.set_interface(UID,'interface_mode','mini','finance');self.s.update_panel(UID,view_screen='interface_module')
        body,k=ui.interface_view(self.s.panel(UID),allow_mini=True);self.assertIn('✅ 📱 Mini App',str(k))
        mid=bot.panel_write(UID,'hello',ui.keyboard([['🏠 Сегодня']]))
        rows=self.tg.messages[UID,mid]['reply_markup']['inline_keyboard'];self.assertEqual(rows[0][0]['web_app']['url'],'https://example.com/mini');self.assertEqual(rows[1][0]['callback_data'],'n:today')
        with patch.dict(os.environ,{'MINI_APP_ENABLED':'0'}):
            mid=bot.panel_write(UID,'fallback',ui.keyboard([['🏠 Сегодня']]))
            self.assertNotIn('web_app',str(self.tg.messages[UID,mid]['reply_markup']))
            self.assertIn('n:today',str(self.tg.messages[UID,mid]['reply_markup']))
    def test_only_finance_private(self):
        for cid,module in ((UID,'forward'),(UID,'reminder'),(-123,'finance')):
            with self.assertRaises(ValueError):self.s.set_interface(cid,'interface_mode','mini',module)
    def test_launch(self):
        mini_app.launch(bot,UID,UID);self.assertIn('web_app',str(self.tg.calls[-1]))
        mini_app.launch(bot,-123,UID);self.assertNotIn('web_app',str(self.tg.calls[-1]))

class HTTP(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from threading import Event
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        s=Storage(tmp.name);ready=Event();ready.set();rules=SimpleNamespace(account_started=lambda:True,known_chats=lambda:[])
        self.bot=SimpleNamespace(STORE=s,BOOT_READY=ready,BOT_TOKEN=TOKEN,PUBLIC_URL='https://example.com',tenant_rules=lambda uid:rules,can_manage=lambda *a:False,today=lambda:'2026-12-07',RESTORE_BUSY=set(),OWNER_ID=0,LOG=bot.LOG)
        p=patch.dict(os.environ,{'MINI_APP_ENABLED':'1'});p.start();self.addCleanup(p.stop)
        async def handler(r):return await mini_app.dispatch(self.bot,r)
        app=web.Application();app.router.add_route('*','/mini{tail:.*}',handler)
        self.client=TestClient(TestServer(app));await self.client.start_server();self.addAsyncCleanup(self.client.close)
    async def test_http_gate(self):
        r=await self.client.get('/mini');self.assertEqual(r.status,200);self.assertIn('no-store',r.headers['Cache-Control']);self.assertNotIn(TOKEN,await r.text())
        r=await self.client.post('/mini/api',json={'action':'day'});self.assertEqual(r.status,403)
        headers={'Authorization':'tma '+sign()}
        r=await self.client.post('/mini/api',json={'action':'day'},headers=headers);self.assertEqual(r.status,200);self.assertEqual((await r.json())['chat'],str(UID))
        r=await self.client.post('/mini/api',json={'action':'day','chat':4321},headers=headers);self.assertEqual(r.status,403)
        r=await self.client.post('/mini/api',json={'action':'day'},headers={**headers,'Origin':'https://evil.example'});self.assertEqual(r.status,403)
        self.bot.BOOT_READY.clear();r=await self.client.post('/mini/api',json={'action':'day'},headers=headers);self.assertEqual(r.status,503)
        with patch.dict(os.environ,{'MINI_APP_ENABLED':'0'}):
            r=await self.client.get('/mini');self.assertEqual(r.status,404)

if __name__=='__main__':unittest.main()
