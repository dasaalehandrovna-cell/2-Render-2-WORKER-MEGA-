import unittest,time,tempfile,hashlib,threading,json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock,patch
from storage import Storage
from finance_parser import Transaction
from forwarding_sql import ForwardStore,ForwardEngine
import mini_app,restore

class ExtendedWeb(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory();self.addCleanup(t.cleanup);self.root=Path(t.name);self.s=Storage(self.root);self.u=1234
        self.r=ForwardStore(self.root,self.u);self.r.account_started=lambda:True;self.r.known_chats=lambda:[]
        self.m=Mock();self.tg=Mock();self.bot=SimpleNamespace(STORE=self.s,BOT_TOKEN='test-token',OWNER_ID=0,RESTORE_BUSY=set(),RESTORE_MUTEX=threading.Lock(),today=lambda:'2026-12-07',tenant_rules=lambda uid:self.r,chat_rules=lambda cid:self.r,can_manage=lambda *a:False,MEGA=self.m,system_routes=lambda:self.r,TG=self.tg,_file_sha256=lambda p:hashlib.sha256(Path(p).read_bytes()).hexdigest())
        self.s.add_transaction(self.u,'web:existing','2026-12-07',Transaction(-100,'ARS','old',False),0)
    def api(self,action,**kw):
        if action in mini_app.FORM_KINDS and 'form_ticket' not in kw:
            f=mini_app.form_begin(self.bot,self.u,self.u,mini_app.FORM_KINDS[action]);kw.update(form_ticket=f['form_ticket'],form_expires=f['expires'])
        return mini_app.data(self.bot,self.u,{'action':action,'currency':'ARS','day':'2026-12-07',**kw})
    def test_timer_expired_and_cross_scope(self):
        self.s.set_timer(self.u,'edit',15);f=self.api('form_begin',kind='edit')
        body=dict(amount='500',note='new',request_id='a'*32,form_ticket=f['form_ticket'],form_expires=f['expires'])
        with patch('mini_app.time.time',return_value=f['expires']+1):
            with self.assertRaises(ValueError):self.api('create',**body)
        with self.assertRaises(ValueError):self.api('create',**{**body,'form_ticket':'bad'})
        self.assertEqual(self.api('day')['count'],1)
        self.s.set_timer(self.u,'edit',0);self.assertEqual(self.api('form_begin',kind='edit')['expires'],0)
    def test_routed_create_real_link_and_dedupe(self):
        self.bot.OWNER_ID=self.u;dst=4321;self.r.set_route(self.u,dst,'finance',True)
        self.tg.call.side_effect=lambda method,*a,**k:{'message_id':50 if method=='sendMessage' else 51}
        engine=ForwardEngine(self.r,self.s,self.tg);self.bot.chat_engine=lambda cid:engine
        def schedule(msg,tx,day,*,routes):
            for route in routes:engine.deliver(msg,route,tx,day)
        engine.schedule=schedule
        for _ in range(2):self.api('create',amount='500',note='linked',request_id='b'*32)
        source=self.s.transaction_by_key(self.u,f'tg:{self.u}:50');copy=self.s.transaction_by_key(dst,f'fwd:{self.u}:50:{dst}')
        self.assertEqual(copy['origin_uid'],source['uid']);self.assertEqual(copy['amount_minor'],500)
        self.assertEqual([x.args[0] for x in self.tg.call.call_args_list],['sendMessage','copyMessage'])
        self.r.set_route(self.u,dst,'finance',False);self.api('create',amount='500',note='linked',request_id='b'*32);self.assertEqual(self.api('day')['count'],2)
    def test_unknown_send_never_retries(self):
        self.bot.OWNER_ID=self.u;self.r.set_route(self.u,4321,'finance',True);self.bot.chat_engine=lambda cid:Mock();self.tg.call.side_effect=RuntimeError('unknown')
        with self.assertRaises(RuntimeError):self.api('create',amount='500',note='linked',request_id='c'*32)
        with self.assertRaises(ValueError):self.api('create',amount='500',note='linked',request_id='c'*32)
        self.tg.call.assert_called_once();self.assertEqual(self.api('day')['count'],1)
    def preview(self,linked=False):
        root=mini_app._restore_root(self.bot);key='d'*32;stage=root/f'{self.u}_{self.u}_{key}';stage.mkdir();archive=stage/'upload.zip'
        with tempfile.TemporaryDirectory() as t:
            source=Storage(t);source.add_transaction(self.u,'new','2026-12-07',Transaction(700,'ARS','restored',False),0,origin_chat_id=99 if linked else None,origin_uid='x' if linked else '')
            restore.export_business(t,archive,[self.u])
        return mini_app.restore_preview(self.bot,self.u,self.u,key,archive)
    def test_restore_strict_not_merge(self):
        p=self.preview();self.assertTrue(p['eligible']);self.tg.send_document_from_path.return_value={'message_id':1}
        self.api('restore_apply',**p,scope='finance');d=self.api('day');self.assertEqual(d['count'],1);self.assertEqual(d['summary']['chat_balance'],'700');self.tg.send_document_from_path.assert_called_once()
        with self.assertRaises(ValueError):self.api('restore_apply',**p,scope='finance')
    def test_restore_no_ack_and_linked_block(self):
        p=self.preview(True);self.assertFalse(p['eligible'])
        with self.assertRaises(ValueError):self.api('restore_apply',**p,scope='finance')
        self.api('restore_cancel',**p);p=self.preview();self.tg.send_document_from_path.return_value=None
        with self.assertRaises(RuntimeError):self.api('restore_apply',**p,scope='finance')
        self.assertEqual(self.api('day')['summary']['chat_balance'],'-100')
    def test_settings_and_google_display(self):
        with self.assertRaises(ValueError):self.api('interface',key='window_mode',value='same')
        with self.assertRaises(ValueError):self.api('interface',key='inline_days',value=1)
        self.api('google_display',key='google_people',value=5);self.assertEqual(self.s.google_display(self.u)[1],5)
        with self.assertRaises(ValueError):self.api('google_display',key='unknown',value=1)
if __name__=='__main__':unittest.main()
