import io, json, os, subprocess, tempfile, threading, time, unittest
from pathlib import Path
from unittest.mock import patch, Mock
from mega_cmd import MegaCMD, MegaCMDStartError
from mega_backup import MegaSnapshots
from test_boot_2718 import ENV

GUEST=subprocess.CalledProcessError(199,['mega-whoami'],stderr=b'MEGACMD_NOT_LOGGED_IN')
IDENTITY=b'Account e-mail: a\n'

class Startup2720(unittest.TestCase):
    def make(self):
        c=MegaCMD(dict(os.environ,MEGACMD_LOGIN_TIMEOUT='240'),'a','b');self.addCleanup(c.close);return c
    def test_already_authenticated_no_login(self):
        c=self.make()
        with patch.object(c,'_exec',side_effect=[b'',IDENTITY,b'']) as run:
            c.ensure_started();c.ensure_started();self.assertEqual([x.args[0] for x in run.call_args_list],['version','whoami']);self.assertEqual(c.reused_sessions,1);self.assertEqual(c.login_attempts,0);c.close()
    def test_retry_reuses_private_home(self):
        m=MegaSnapshots('unused',environ=ENV)
        c=self.make();home=Path(c.home.name);(home/'marker').write_text('cache')
        with patch('mega_backup.MegaCMD',return_value=c) as factory,patch.object(c,'_exec',side_effect=[b'',GUEST,subprocess.CalledProcessError(1,['mega-login'],stderr=b'network timeout'),b'',IDENTITY,b'']):
            with self.assertRaises(RuntimeError):m._setup()
            self.assertTrue((home/'marker').exists());self.assertIs(m._rc,c);self.assertIsNone(m._rclone_env)
            self.assertTrue(m._setup());self.assertEqual(factory.call_count,1);self.assertEqual(c.login_attempts,1);self.assertEqual(c.reused_sessions,1);c.close()
    def test_ambiguous_session_does_not_login(self):
        c=self.make()
        with patch.object(c,'_exec',side_effect=[b'',subprocess.CalledProcessError(1,['mega-whoami'],stderr=b'network timeout'),b'']) as run:
            with self.assertRaises(MegaCMDStartError):c.ensure_started()
            self.assertEqual(c.login_attempts,0);self.assertEqual(run.call_count,2);c.close()
    def test_wrong_identity_refused(self):
        c=self.make()
        with patch.object(c,'_exec',side_effect=[b'',b'Account e-mail: wrong\n',b'']):
            with self.assertRaisesRegex(MegaCMDStartError,'ACCOUNT_MISMATCH'):c.ensure_started()
            self.assertFalse(c.status()['running']);c.close()
    def test_blank_identity_refused(self):
        c=self.make()
        with patch.object(c,'_exec',side_effect=[b'',b'',b'']):
            with self.assertRaisesRegex(MegaCMDStartError,'IDENTITY_UNVERIFIED'):c.ensure_started()
            c.close()
    def test_real_process_not_killed_by_heartbeat(self):
        c=self.make();c._heartbeat_seconds=.02
        root=Path(c.home.name);p=root/'mega-login';p.write_text('#!/bin/sh\nsleep 0.15\nprintf done\n');p.chmod(0o700);c.env['PATH']=str(root)+':'+os.environ['PATH']
        with self.assertLogs('finance26.mega.cmd',level='INFO') as logs:
            result=c._exec('login',[],None)
        self.assertEqual(result,b'done');self.assertIn('waiting stage=',str(logs.output));self.assertIn('megacmd_rss_bytes',str(logs.output));self.assertIsNone(c.login_timeout)
    def test_numeric_guest_status(self):
        c=self.make()
        with patch.object(c,'_wait_startup',return_value=subprocess.CompletedProcess([],199,b'',b'')):
            with self.assertRaises(subprocess.CalledProcessError) as ctx:c._exec('whoami',[],None)
            self.assertEqual(ctx.exception.stderr,b'MEGACMD_NOT_LOGGED_IN')
    def test_no_debug_default(self):
        c=self.make();self.assertNotIn('MEGACMD_LOGLEVEL',c.env)

class Diagnostic2720(unittest.TestCase):
    def test_gate_http_and_no_storage(self):
        import bot
        class Handler:
            path='/webhook'
            def __init__(self,update):
                data=json.dumps(update).encode();self.headers={'X-Telegram-Bot-Api-Secret-Token':'secret','Content-Length':str(len(data))};self.rfile=io.BytesIO(data);self.wfile=io.BytesIO();self.status=None
            def send_response(self,status):self.status=status
            def send_header(self,*args):pass
            def end_headers(self):pass
        def update(sender=123,text='/status',kind='private',**extra):return {'message':{'chat':{'id':123,'type':kind},'from':{'id':sender},'text':text,**extra}}
        with patch.object(bot,'BOOT_READY',threading.Event()),patch.object(bot,'OWNER_ID',123),patch.object(bot,'WEBHOOK_SECRET','secret'),patch.object(bot,'TG',Mock()) as tg,patch.object(bot,'STORE',Mock()) as store,patch.object(bot,'handle_update') as normal:
            for u,code in [(update(),200),(update(text='/memory'),200),(update(text='100 расход'),503),(update(sender=99),503),(update(kind='group'),503),(update(forward_origin={ 'type':'user'}),503)]:
                h=Handler(u);bot.Handler.do_POST(h);self.assertEqual(h.status,code)
            self.assertEqual(tg.call.call_count,2);self.assertEqual(store.mock_calls,[]);normal.assert_not_called()
            bot.BOOT_READY.set();h=Handler(update(text='100 расход'));bot.Handler.do_POST(h);self.assertEqual(h.status,200);normal.assert_called_once()
    def test_register_before_ready(self):
        import bot
        ready=threading.Event();registered=threading.Event();called=threading.Event()
        def call(method,*args,**kwargs):
            self.assertEqual(method,'setWebhook');called.set()
        with patch.object(bot,'BOOT_READY',ready),patch.object(bot,'WEBHOOK_REGISTERED',registered),patch.object(bot,'BOT_TOKEN','fake'),patch.object(bot,'PUBLIC_URL','https://example.invalid'),patch.object(bot,'WEBHOOK_SECRET','fake'),patch.object(bot,'TG',Mock(call=call)),patch.object(bot,'notify_owner_ready_once',Mock()),patch.object(bot,'_bot_username',Mock()):
            t=threading.Thread(target=bot.register_webhook,daemon=True);t.start();self.assertTrue(called.wait(2));self.assertTrue(registered.wait(2));self.assertFalse(bot.notify_owner_ready_once.called)
            ready.set();t.join(2);self.assertFalse(t.is_alive())
