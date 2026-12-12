import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch, MagicMock
from contextlib import closing
import bot
import google_menu as gm
import google_sheets as gs
from storage import Storage
from finance_parser import Transaction
from test_bot_271 import FakeTG

OWNER=120011; USER=120012; OTHER=120013
OWNER_SHEET='owner_'+'a'*30; USER_SHEET='user_'+'b'*30
DAY='2026-11-24'

class GoogleTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        self.store=Storage(tmp.name)
        self.tg=FakeTG()
        for name,value in [('STORE',self.store),('OWNER_ID',OWNER),('TG',self.tg)]:
            p=patch.object(bot,name,value);p.start();self.addCleanup(p.stop)
        p=patch.object(bot.MEGA,'mark_dirty');p.start();self.addCleanup(p.stop)
        p=patch.dict(os.environ,{'GOOGLE_SHEETS_SPREADSHEET_ID':OWNER_SHEET});p.start();self.addCleanup(p.stop)
        p=patch.object(gs,'service_email',return_value='bot@example.iam.gserviceaccount.com');p.start();self.addCleanup(p.stop)
        gm.STATUS.clear();gm.JOBS.clear()
        self.store.update_panel(USER,view_screen='day',view_date=DAY,currency='ARS')
        self.store.update_panel(OWNER,view_screen='day',view_date=DAY,currency='ARS')
    def add(self,cid,key,day,amount,currency,note):
        self.store.add_transaction(cid,key,day,Transaction(amount,currency,note,False),1)
    def test_link_strict(self):
        self.assertEqual(gs.sheet_id('https://docs.google.com/spreadsheets/d/'+USER_SHEET+'/edit?usp=sharing#gid=0'),USER_SHEET)
        for url in ('https://evil.com/spreadsheets/d/'+USER_SHEET+'/edit','https://docs.google.com.evil/spreadsheets/d/'+USER_SHEET+'/edit','http://docs.google.com/spreadsheets/d/'+USER_SHEET+'/edit','https://docs.google.com/spreadsheets/d/short/edit'):
            with self.assertRaises(gs.GoogleError):gs.sheet_id(url)
    def test_owner_env_only_isolation(self):
        self.assertEqual(gm.target(bot,OWNER),OWNER_SHEET)
        self.assertEqual(gm.target(bot,USER),'')
        bot.tenant_rules(OWNER).set_setting(OWNER,gm.KEY,USER_SHEET)
        self.assertEqual(gm.target(bot,OWNER),OWNER_SHEET)
        bot.tenant_rules(USER).set_setting(USER,gm.KEY,USER_SHEET)
        self.assertEqual(gm.target(bot,USER),USER_SHEET)
        self.assertEqual(gm.target(bot,OTHER),'')
        bot.tenant_rules(USER).set_setting(USER,gm.KEY,OWNER_SHEET)
        with self.assertRaises(gs.GoogleError):gm.target(bot,USER)
        self.assertEqual(gm.target(bot,-100123),'')
        self.assertTrue(gm.handle(bot,-100123,OWNER,gm.HOME))
    def test_google_menu_bottom_keyboard(self):
        self.assertTrue(bot.handle_menu(USER,USER,gm.HOME))
        self.assertEqual(self.store.panel(USER)['view_screen'],'google_home')
        sent=[p for m,p in self.tg.calls if m=='sendMessage' and 'keyboard' in p.get('reply_markup',{})]
        self.assertTrue(sent)
        self.assertIn(gm.CONNECT,str(sent[-1]['reply_markup']['keyboard']))
        self.assertTrue(bot.handle_menu(USER,USER,gm.CONNECT))
        self.assertEqual(self.store.state(USER,USER)['action'],'google_link')
        text,_=gm.view(bot,USER,'google_connect')
        self.assertIn('шаг 1/3',text)
        gm.handle(bot,USER,USER,gm.STEP_SHARE)
        text,_=gm.view(bot,USER,'google_connect_share')
        self.assertIn('Редактор',text);self.assertIn('bot@example.iam.gserviceaccount.com',text)
        gm.handle(bot,USER,USER,gm.STEP_CODE)
        text,_=gm.view(bot,USER,'google_connect_code')
        self.assertIn(self.store.state(USER,USER)['record_uid'],text)
    def _sync_run(self,b,cid,job,success):return job()
    def test_connect_verified_and_durable(self):
        gm.handle(bot,USER,USER,gm.HOME);gm.handle(bot,USER,USER,gm.CONNECT)
        code=self.store.state(USER,USER)['record_uid']
        with patch.object(gm,'_run',side_effect=self._sync_run), patch.object(gs,'Client') as client:
            self.assertTrue(gm.consume(bot,USER,USER,'https://docs.google.com/spreadsheets/d/'+USER_SHEET+'/edit'))
            client.return_value.verify.assert_called_once_with(USER_SHEET,code)
        self.assertEqual(gm.target(bot,USER),USER_SHEET)
        self.assertIsNone(self.store.state(USER,USER))
        self.assertEqual(self.store.panel(USER)['view_screen'],'google_home')
        with bot.tenant_rules(USER).connection(USER) as db:
            ev=db.execute("SELECT row_json FROM critical_events WHERE table_name='settings' AND row_json LIKE '%google_spreadsheet_id%' ORDER BY id DESC LIMIT 1").fetchone()
            self.assertIn(USER_SHEET,ev[0])
        gm.handle(bot,USER,USER,gm.DISCONNECT);gm.handle(bot,USER,USER,gm.CONFIRM)
        self.assertEqual(gm.target(bot,USER),'')
    def test_bad_access_and_link_not_finance(self):
        gm.handle(bot,USER,USER,gm.HOME);gm.handle(bot,USER,USER,gm.CONNECT)
        with patch.object(gm,'_run',side_effect=self._sync_run),patch.object(gs,'Client') as client:
            self.assertTrue(gm.consume(bot,USER,USER,OWNER_SHEET));client.return_value.verify.assert_not_called()
            client.return_value.verify.side_effect=gs.GoogleError('no editor')
            with self.assertRaises(gs.GoogleError):gm.consume(bot,USER,USER,USER_SHEET)
        self.assertEqual(gm.target(bot,USER),'')
        url='https://docs.google.com/spreadsheets/d/'+USER_SHEET+'/edit'
        # Direct links without the pending state are never interpreted as transactions.
        self.store.clear_state(USER,USER)
        bot.handle_finance_message({'chat':{'id':USER,'type':'private'},'from':{'id':USER},'message_id':123,'text':url})
        self.assertFalse(self.store.export_ledger(USER))
        self.assertTrue(bot._routing_control(url))
    def test_report_ledger_currency_and_period(self):
        self.add(USER,'a','2026-11-23',10000,'ARS','opening')
        self.add(USER,'b',DAY,-2000,'ARS','=IMPORTXML("x")')
        self.add(USER,'c',DAY,300,'USD','income')
        self.add(USER,'d',DAY,0,'USD','zero')
        self.add(OTHER,'secret',DAY,20000,'ARS','other user secret')
        rows=gs.report_rows(self.store,USER,DAY,DAY)
        summary={r[0]:r for kind,r in rows if kind=='summary'}
        self.assertEqual(summary['ARS'][1:5],[100,0,20,80]);self.assertEqual(summary['USD'][1:5],[0,3,0,3])
        self.assertEqual(len([1 for kind,r in rows if kind=='record']),3)
        self.assertNotIn('other user secret',str(rows));self.assertIn('Без статьи',str(rows))
        body=gs.report_requests(1,'Test',rows)
        self.assertNotIn('formulaValue',str(body));self.assertIn('IMPORTXML',str(body));self.assertIn('note',str(body))
        self.assertEqual(gs.period('thu',DAY),('2026-11-19','2026-11-25'))
        self.assertEqual(gs.period('month',DAY),('2026-11-01','2026-11-30'))
    def test_verify_writes_only_proof_and_publish_confirmation(self):
        c=gs.Client();c.token='mock'
        with patch.object(c,'call',return_value={'sheets':[{'properties':{'sheetId':456,'title':'Pereprava-test'}}]}) as req:
            c.verify(USER_SHEET,'Pereprava-test')
            self.assertEqual(req.call_count,2)
            payload=req.call_args.args[2]
            self.assertEqual(payload['requests'][0]['updateCells']['start']['sheetId'],456)
            with self.assertRaises(gs.GoogleError):c.verify(USER_SHEET,'Pereprava-wrong')
        with patch.object(gs.secrets,'randbelow',return_value=100),patch.object(c,'call',return_value={'replies':[{'addSheet':{'properties':{'sheetId':101}}}]}) as req:
            url=c.publish(USER_SHEET,'Test',[('header',['Дата'])])
            self.assertTrue(url.endswith('#gid=101'));self.assertEqual(req.call_count,1)
        with patch.object(c,'call',return_value={}):
            with self.assertRaises(gs.GoogleError):c.publish(USER_SHEET,'Test',[('header',['Дата'])])
    def test_export_dispatch_own_only(self):
        bot.tenant_rules(USER).set_setting(USER,gm.KEY,USER_SHEET)
        self.add(USER,'u',DAY,100,'ARS','user')
        self.add(OWNER,'o',DAY,900,'ARS','owner secret')
        gm.handle(bot,USER,USER,gm.HOME)
        with patch.object(gm,'_run',side_effect=self._sync_run),patch.object(gs,'Client') as client:
            gm.handle(bot,USER,USER,'📊 Google · День')
            sid,title,rows=client.return_value.publish.call_args.args
            self.assertEqual(sid,USER_SHEET);self.assertIn('user',str(rows));self.assertNotIn('owner secret',str(rows))

    def test_google_binding_replayed_from_critical_rows(self):
        import sqlite3, gzip, json
        from critical_recovery import replay_one
        rules=bot.tenant_rules(USER)
        self.assertEqual(rules.get_setting(USER,gm.KEY,''),'')
        snapshot=Path(self.store.root)/'before.sqlite3'
        with closing(rules.connect(USER)) as live, closing(sqlite3.connect(snapshot)) as clone:
            live.backup(clone)
            before=live.execute('SELECT COALESCE(MAX(id),0) FROM critical_events').fetchone()[0]
        rules.set_setting(USER,gm.KEY,USER_SHEET)
        with closing(rules.connect(USER)) as live:
            events=[{'seq':r[0],'table':r[1],'action':r[2],'key':json.loads(r[3]),'row':json.loads(r[4])}
                    for r in live.execute('SELECT id,table_name,action,key_json,row_json FROM critical_events WHERE id>? ORDER BY id',(before,))]
        tail=Path(self.store.root)/'tail.json.gz'
        with gzip.open(tail,'wt') as fp:json.dump({'kind':'pereprava_critical_cumulative_v2','chat_id':USER,'module':'forwarding','events':events},fp)
        self.assertEqual(replay_one(snapshot,'forwarding',[tail]),1)
        with closing(sqlite3.connect(snapshot)) as db:
            self.assertEqual(db.execute('SELECT value FROM settings WHERE key=?',(gm.KEY,)).fetchone()[0],USER_SHEET)
    def test_real_jwt_signing_with_mock_token_exchange(self):
        import base64, json, subprocess, urllib.parse
        with tempfile.TemporaryDirectory() as tmp:
            key=Path(tmp)/'key.pem';pub=Path(tmp)/'pub.pem'
            subprocess.run(['openssl','genpkey','-algorithm','RSA','-pkeyopt','rsa_keygen_bits:2048','-out',str(key)],check=True,capture_output=True)
            subprocess.run(['openssl','pkey','-in',str(key),'-pubout','-out',str(pub)],check=True,capture_output=True)
            info={'type':'service_account','client_email':'test@example.iam.gserviceaccount.com','private_key':key.read_text()}
            with patch.dict(os.environ,{'GOOGLE_SERVICE_ACCOUNT_JSON':json.dumps(info)}),patch.object(gs,'_request',return_value={'access_token':'synthetic'}) as req:
                c=gs.Client();c.authorize();self.assertEqual(c.token,'synthetic')
                self.assertEqual(req.call_args.args[0],gs.TOKEN)
                jwt=urllib.parse.parse_qs(req.call_args.args[1].decode())['assertion'][0]
            h,p,signature=jwt.split('.')
            claims=json.loads(base64.urlsafe_b64decode(p+'='*(-len(p)%4)))
            self.assertEqual(claims['iss'],info['client_email']);self.assertEqual(claims['scope'],gs.SCOPE)
            sig=Path(tmp)/'sig';sig.write_bytes(base64.urlsafe_b64decode(signature+'='*(-len(signature)%4)))
            result=subprocess.run(['openssl','dgst','-sha256','-verify',str(pub),'-signature',str(sig)],input=(h+'.'+p).encode(),capture_output=True,check=True)
            self.assertIn(b'Verified OK',result.stdout)

if __name__=='__main__':unittest.main()
