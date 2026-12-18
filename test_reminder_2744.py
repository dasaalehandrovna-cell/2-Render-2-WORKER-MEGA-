"""Two loopback HTTP servers; the only emulated service is Telegram."""
import json, os, socket, subprocess, sys, tempfile, threading, time, unittest, urllib.request, urllib.error, sqlite3
from pathlib import Path
from unittest.mock import patch
from contextlib import closing, ExitStack
from http.server import ThreadingHTTPServer
from storage import Storage
from mega_backup import MegaSnapshots
import shutil
from test_panel_2722 import TG
from panel_ui import PanelUI
import bot,reminder_bridge as rem

CID=123456;KEY='test-only-bridge-key'
class Bridge(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name)
        self.store=Storage(self.root/'finance');self.tg=TG();self.stack=ExitStack();self.addCleanup(self.stack.close)
        for name,value in [('STORE',self.store),('TG',self.tg),('OWNER_ID',CID),('PANEL_UI',PanelUI()),('WEBHOOK_SECRET','test-secret')]:self.stack.enter_context(patch.object(bot,name,value))
        self.stack.enter_context(patch.object(bot,'remember_for_system_owner',return_value=False));self.stack.enter_context(patch.object(bot.MEGA,'mark_dirty'))
        self.stack.enter_context(patch.object(rem,'KEY',KEY))
        self.cloud=self.root/'cloud';(self.cloud/'rem-test').mkdir(parents=True)
        mega=MegaSnapshots(self.root/'finance',environ={'MEGA_ENABLED':'1','MEGA_BACKUP_DIR_mini':'rem-test','MEGA_EMAIL':'unused','MEGA_PASSWORD':'unused','RCLONE_BIN':str(Path(__file__).with_name('fake_rclone_275.py'))})
        mega._rclone_env=dict(os.environ,FAKE_MEGA_ROOT=str(self.cloud))
        self.stack.enter_context(patch.object(bot,'MEGA',mega));ready=threading.Event();ready.set();self.stack.enter_context(patch.object(bot,'BOOT_READY',ready))
        self.main=ThreadingHTTPServer(('127.0.0.1',0),bot.Handler);threading.Thread(target=self.main.serve_forever,daemon=True).start();self.addCleanup(self.main.server_close);self.addCleanup(self.main.shutdown)
        self.main_url=f'http://127.0.0.1:{self.main.server_port}'
        source=os.getenv('REMINDER_TEST_SOURCE');self.rem_source=Path(source) if source else None
        if self.rem_source is None or not (self.rem_source/'bot.py').is_file():self.skipTest('set REMINDER_TEST_SOURCE to extracted reminder server archive')
        with closing(socket.socket()) as s:s.bind(('127.0.0.1',0));port=s.getsockname()[1]
        self.rem_url=f'http://127.0.0.1:{port}';self.stack.enter_context(patch.object(rem,'URL',self.rem_url))
        self.env={**os.environ,'B_T':'','ID':str(CID),'ALLOWED_USER_IDS':'','ALLOWED_CHAT_IDS':'','DATA_DIR':str(self.root/'reminders'),'DISPATCHER_URL':self.main_url,'DISPATCHER_KEY':KEY,'PORT':str(port)}
        self.start_remote()
    def start_remote(self):
        self.proc=subprocess.Popen([sys.executable,'-c','import bot; bot.r.run()'],cwd=self.rem_source,env=self.env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        proc=self.proc
        def stop():
            if proc.poll() is not None:return
            proc.terminate()
            try:proc.wait(3)
            except subprocess.TimeoutExpired:proc.kill();proc.wait()
        self.addCleanup(stop)
        for _ in range(200):
            if self.proc.poll() is not None:self.fail('Reminder process stopped')
            try:
                with urllib.request.urlopen(self.rem_url+'/readyz',timeout=.2) as r:self.assertTrue(json.load(r)['ok'])
                break
            except (OSError,urllib.error.HTTPError):time.sleep(.05)
        else:self.fail('Reminder HTTP server did not start')
    def msg(self,text,mid):return {'chat':{'id':CID,'type':'private','first_name':'Test'},'from':{'id':CID,'is_bot':False},'message_id':mid,'text':text,'date':int(time.time())}
    def press(self,caption,mid):bot.handle_message(self.msg(caption,mid))
    def callback(self,mid,data):bot.handle_callback({'id':f'cb-{mid}-{data}','from':{'id':CID,'is_bot':False},'message':{'message_id':mid,'chat':{'id':CID,'type':'private'}},'data':data})
    def webhook_callback(self,mid,data):
        raw={'callback_query':{'id':f'webhook-{mid}-{time.time_ns()}','from':{'id':CID,'is_bot':False},'message':{'message_id':mid,'chat':{'id':CID,'type':'private'}},'data':data}}
        req=urllib.request.Request(self.main_url+'/webhook',data=json.dumps(raw).encode(),headers={'X-Telegram-Bot-Api-Secret-Token':'test-secret','Content-Type':'application/json'},method='POST')
        with urllib.request.urlopen(req,timeout=10) as resp:self.assertEqual(resp.status,200)
    def wait_for(self,condition):
        for _ in range(200):
            if condition():return
            time.sleep(.05)
        self.fail('Webhook did not complete')
    def last_inline(self):
        return next((mid,msg) for (cid,mid),msg in reversed(list(self.tg.messages.items())) if cid==CID and (msg.get('reply_markup') or {}).get('inline_keyboard'))
    def test_full_roundtrip(self):
        self.store.set_interface(CID,'interface_mode','hybrid','reminder');self.store.set_interface(CID,'window_mode','same','reminder')
        self.press(rem.HOME,10);self.assertEqual(self.store.panel(CID)['view_screen'],'business_modes')
        self.press(rem.REMINDERS,11);self.assertEqual(self.store.panel(CID)['view_screen'],'reminder')
        mid,m=self.last_inline();self.assertIn('НАПОМИНАЛКИ',m['text']);self.callback(mid,'rem:add');self.press('1000 Проверить насос',12)
        mid,m=self.last_inline();self.assertIn('1000 Проверить насос',m['text']);self.assertTrue(self.store.is_reminder_input(CID,12))
        key=next(b['callback_data'].split(':')[2] for row in m['reply_markup']['inline_keyboard'] for b in row if b['callback_data'].startswith('rem:preview:'))
        self.callback(mid,'rem:interval:'+key);self.callback(mid,'rem:intset:'+key+':30');self.callback(mid,'rem:preview:'+key);self.callback(mid,'rem:on:'+key)
        path=self.root/'reminders'/f'chat_{CID}.sqlite3'
        with closing(sqlite3.connect(path)) as db:
            self.assertEqual(db.execute('SELECT text,interval,enabled FROM reminders WHERE id=?',(key,)).fetchone(),('1000 Проверить насос',30,1))
            # Force one due cycle in a daytime window, then run the actual delivery code.
            db.execute("UPDATE reminders SET start_date='2000-01-01',end_date='',start_hour=0,end_hour=23,next_at='2000-01-01T00:00:00-03:00' WHERE id=?",(key,));db.commit()
        self.press(rem.FINANCE,13);self.assertEqual(self.store.panel(CID)['view_screen'],'day')
        bot.handle_edited_message(self.msg('2000 Проверить насос',12))
        self.assertEqual(self.store.message_transactions(CID,f'tg:{CID}:12'),[])
        result=subprocess.run([sys.executable,'-c',f'import bot; [bot.deliver({CID},k) for k in bot.claim_cycle({CID},"{key}",bot.now())]'],cwd=self.rem_source,env=self.env,capture_output=True,text=True,timeout=15)
        self.assertEqual(result.returncode,0,result.stderr)
        mid,m=self.last_inline();self.assertIn('⏰ 1000 Проверить насос',m['text']);data=m['reply_markup']['inline_keyboard'][0][0]['callback_data'];self.assertTrue(data.startswith('rd:'));self.webhook_callback(mid,data)
        self.wait_for(lambda: 'Повторы остановлены' in self.tg.messages.get((CID,mid),{}).get('text',''))
        with closing(sqlite3.connect(path)) as db:self.assertEqual(db.execute('SELECT completed,enabled,next_at FROM reminders WHERE id=?',(key,)).fetchone(),(1,0,''))
        self.webhook_callback(mid,data);self.wait_for(lambda: 'Уже выполнено' in self.tg.messages.get((CID,mid),{}).get('text',''))
        self.assertEqual(self.store.panel(CID)['view_screen'],'day')
    def test_auth_and_unavailable(self):
        req=urllib.request.Request(self.main_url+'/v1/telegram',data=b'{}',headers={'Authorization':'Bearer wrong','X-Module':'reminders'},method='POST')
        with self.assertRaises(urllib.error.HTTPError) as cm:urllib.request.urlopen(req,timeout=2)
        self.assertEqual(cm.exception.code,403)
        with self.assertRaises(ValueError):rem.effect(bot,{'method':'get_me','params':{}})
        with patch.object(rem,'request',side_effect=TimeoutError):
            self.press(rem.REMINDERS,21);self.press('99999 text',22);self.press(rem.FINANCE,23)
        self.assertEqual(self.store.panel(CID)['view_screen'],'day');self.assertEqual(self.store.message_transactions(CID,f'tg:{CID}:22'),[])

if __name__=='__main__':unittest.main()
