"""Parity fixes: signed owner change, fresh group ticket, explicit handoff, offline package."""
import hashlib,json,tempfile,unittest,zipfile
from pathlib import Path
from unittest.mock import patch
from contextlib import closing
import sqlite3
import bot,mini_app,restore
from test_mini_app_2773 import ExtendedWeb
from test_mini_app_2774 import SharedMenu
from storage import Storage
from finance_parser import Transaction
from forwarding_sql import ForwardStore

class Parity(SharedMenu):
    def test_group_choice_renews_ticket(self):
        d=self.api('menu_open',screen='settings')
        b=next(b for row in d['rows'] for b in row if b.get('native')=='group')
        x=self.click(d,b['label'])
        self.assertEqual(x['group_input'],'group');self.assertNotEqual(x['nonce'],d['nonce'])
        with patch.object(bot,'_user_attach_group_from_private',return_value=True) as attach:
            self.api('menu_input',fingerprint=x['fingerprint'],ticket=x['ticket'],expires=x['expires'],value='-1001234567890',group=x['group_input'])
            attach.assert_called_once_with(self.uid,'-1001234567890')
    def test_handoff_clears_only_current_session(self):
        d=self.api('menu_open',screen='currencies');x=self.click(d,'➕ Другая валюта')
        with self.assertRaises(ValueError):self.api('menu_leave',nonce=d['nonce'])
        self.assertEqual(self.s.state(self.uid,self.uid)['action'],'currency_add')
        self.api('menu_leave',nonce=x['nonce']);self.assertIsNone(self.s.state(self.uid,self.uid))
        self.assertEqual(self.s.panel(self.uid)['web_menu_active'],0)
        self.assertEqual(self.api('day')['count'],1)
    def test_native_picker_real_telegram(self):
        d=self.api('menu_open',screen='settings')
        x=self.api('native_picker',kind='group',nonce=d['nonce'])
        self.assertTrue(x['close']);method,params=self.tg.calls[-1];self.assertEqual(method,'sendMessage')
        self.assertEqual(params['chat_id'],self.uid)
        self.assertEqual(params['reply_markup']['keyboard'][0][0]['request_chat']['request_id'],2688)
        self.assertFalse(self.s.panel(self.uid)['web_menu_active'])
        with self.assertRaises(PermissionError):self.api('native_picker',kind='forward_group')
    def test_owner_conditional_update_and_permission(self):
        with patch.object(bot,'OWNER_ID',self.uid):
            d=self.api('forward');self.assertTrue(d['primary']);self.assertEqual(d['additional_owner'],'0')
            f=self.api('form_begin',kind='forward');form=dict(form_ticket=f['form_ticket'],form_expires=f['expires'])
            self.api('forward_owner_set',owner='4321',expected='0',**form)
            self.assertTrue(bot.forwarding_owner(4321))
            with self.assertRaises(ValueError):self.api('forward_owner_set',owner='5678',expected='0',**form)
            self.api('forward_owner_set',owner='0',expected='4321',**form);self.assertFalse(bot.forwarding_owner(4321))
        with self.assertRaises(PermissionError):self.api('forward_owner_set',owner='4321',expected='0',**form)

class RecoveryPackage(ExtendedWeb):
    def test_full_package_delivered_not_applied(self):
        p=self.preview(True)
        def send(uid,name,path,**kw):
            with zipfile.ZipFile(path) as z:
                self.assertIn('main/chat_1234/finance.sqlite3',z.namelist())
                report=json.loads(z.read('RECOVERY.json'));self.assertEqual(report['external_links'],[99]);self.assertFalse(report['install_automatically'])
            return {'message_id':42}
        self.tg.send_document_from_path.side_effect=send
        r=self.api('restore_prepare',**p);self.assertEqual(r['report']['chat_ids'],[self.u]);self.assertEqual(self.api('day')['summary']['chat_balance'],'-100')
        with self.assertRaises(ValueError):self.api('restore_prepare',**p)
    def test_full_prepare_rebuilds_reminder_rows(self):
        def ev(table,row):
            return dict(event_id=f'reminders:{self.u}:{table}:{row["id"]}:{row["revision"]}',role='reminders',chat_id=self.u,entity=table,row_id=row['id'],revision=row['revision'],payload=json.dumps(row))
        a='a'*24;b='b'*24
        rows=[ev('reminders',dict(id=a,text='Test',interval=30,start_date='2026-12-07',end_date='',start_hour=8,end_hour=22,next_at='2026-12-07T08:00:00-03:00',enabled=1,completed=0,revision=2)),ev('targets',dict(id=b,reminder_id=a,chat_id=self.u,enabled=1,revision=1))]
        with tempfile.TemporaryDirectory() as tmp:
            archive=Path(tmp)/'business.zip';out=Path(tmp)/'install'
            restore.export_business(self.root,archive,[self.u],reminder_rows=[(self.u,rows)],reminder_status='verified_mega')
            r=restore.prepare_install(archive,out);self.assertEqual(r['reminder_rows'],2)
            with closing(sqlite3.connect(out/'reminder-data'/f'chat_{self.u}.sqlite3')) as db:
                self.assertEqual(db.execute('SELECT text,revision,delivery_route FROM reminders').fetchone(),('Test',2,'auto'))
                self.assertEqual(db.execute('SELECT reminder_id,chat_id FROM targets').fetchone(),(a,self.u))
            with self.assertRaises(FileExistsError):restore.prepare_install(archive,out)
    def test_inbound_archive_routes_block_local_swap(self):
        stage=mini_app._restore_root(self.bot)/f'{self.u}_{self.u}_{"e"*32}';stage.mkdir();archive=stage/'upload.zip';other=-1001234567890
        self.bot.can_manage=lambda cid,*args:cid==other
        with tempfile.TemporaryDirectory() as tmp:
            st=Storage(tmp);st.add_transaction(self.u,'new','2026-12-07',Transaction(700,'ARS','restored',False),0)
            f=ForwardStore(tmp,self.u);f.set_route(other,self.u,'normal',True)
            restore.export_business(tmp,archive,[self.u,other])
        p=mini_app.restore_preview(self.bot,self.u,self.u,'e'*32,archive);self.assertFalse(p['eligible'])

if __name__=='__main__':unittest.main()
