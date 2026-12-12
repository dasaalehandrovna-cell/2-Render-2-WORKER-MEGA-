import hashlib,json,sqlite3,tempfile,unittest,zipfile
from contextlib import closing
from pathlib import Path
from unittest.mock import patch,Mock
import bot,restore,ui,critical_sql
from finance_parser import Transaction
from forwarding_sql import ForwardStore
from storage import Storage
from test_bot_271 import FakeTG

CID=120031; DAY='2026-12-07'

class Unassigned(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory();self.addCleanup(t.cleanup)
        self.s=Storage(t.name);self.s.update_panel(CID,view_date=DAY,currency='ARS')
        self.cat=self.s.save_category_details(CID,'ARS','Еда','bread')
        for k,v,n,cc in [('a',-100,'unassigned','ARS'),('b',-200,'bread','ARS'),('c',300,'income','ARS'),('d',0,'zero','ARS'),('e',-500,'other','USD')]:
            self.s.add_transaction(CID,k,DAY,Transaction(v,cc,n,False),12)
    def test_system_category_only_expenses(self):
        r=self.s.article_report(CID,DAY,DAY,'ARS',0)
        self.assertEqual(r['total'],100);self.assertEqual(r['articles'][0]['category_id'],0)
        self.assertEqual([x['note'] for x in r['entries']],['unassigned'])
        self.assertEqual(self.s.article_report(CID,DAY,DAY,'ARS')['total'],300)
        self.assertEqual(self.s.category_stat(CID,0,DAY,'ARS'),dict(expense=100,income=0,count=1))
        self.assertEqual(self.s.category_month_stat(CID,0,DAY[:7],'ARS')['count'],1)
        self.assertEqual(self.s.category_month_totals(CID,'ARS',DAY[:7])[0],100)
        self.assertEqual([x['note'] for x in self.s.entries(CID,DAY,'ARS',category_id=0)[0]],['unassigned'])
        self.assertEqual(self.s.category(CID,0,'ARS')['name'],'Без статьи')
        text,markup=ui.category_details(self.s,CID,0,DAY,'ARS')
        self.assertIn('unassigned',text);self.assertNotIn('income',text);self.assertNotIn('Удалить статью',str(markup))
        row=self.s.transaction_by_key(CID,'a');self.s.assign_category(CID,row['uid'],'ARS',self.cat)
        self.assertEqual(self.s.article_report(CID,DAY,DAY,'ARS',0)['total'],0)
        self.s.assign_category(CID,row['uid'],'ARS',None)
        self.assertEqual(self.s.article_report(CID,DAY,DAY,'ARS',0)['total'],100)
        self.assertTrue(self.s.verify_finance(CID)['ok'])
    def test_menu(self):
        with patch.object(bot,'STORE',self.s),patch.object(bot,'TG',FakeTG()),patch.object(bot,'chat_rules',return_value=None),patch.object(bot,'chat_owner',return_value=CID),patch.object(bot,'restore_menu_action',return_value=False):
            def press(x):self.assertTrue(bot.handle_menu(CID,CID,x,chat_type='private'))
            press('📁 Статьи');press('📁 Без статьи');self.assertEqual(self.s.panel(CID)['report_category'],0)
            press('📁 Открыть без статьи');self.assertEqual(self.s.panel(CID)['category_id'],0)
            press('📚 Отчёт без статьи');self.assertEqual(self.s.panel(CID)['report_category'],0)
            press('🔎 Фильтр статьи');press('📁 Все расходы');self.assertIsNone(self.s.panel(CID)['report_category'])
            press('🔎 Фильтр статьи');press('📁 Фильтр · Без статьи');self.assertEqual(self.s.panel(CID)['report_category'],0)

class BusinessExport(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory();self.addCleanup(t.cleanup);self.root=Path(t.name)
        self.s=Storage(self.root/'db');self.r=ForwardStore(self.s.root,CID)
        for cid in (CID,CID+1,-123):self.s.add_transaction(cid,'one',DAY,Transaction(-123,'ARS','test',False),1)
        self.s.update_panel(CID,operation_style=7,message_id=444);self.s.set_state(CID,CID,'edit');self.s.set_edit_prompt_id(CID,CID,445)
        self.r.set_setting(CID,'finance_mode','compact')
    def test_roundtrip_business_and_reminders(self):
        key='a'*24;e={'role':'reminders','chat_id':CID,'entity':'reminders','row_id':key,'revision':1,'event_id':f'reminders:{CID}:reminders:{key}:1','payload':json.dumps({'id':key,'revision':1,'text':'reminder'})}
        a=self.root/'a.zip';out=self.root/'out'
        self.assertEqual(restore.export_business(self.s.root,a,[CID],reminder_rows=[(CID,[e])],reminder_status='verified_mega'),4)
        with zipfile.ZipFile(a) as z:
            manifest=json.loads(z.read('manifest.json'));self.assertEqual(manifest['chat_ids'],[CID]);self.assertEqual(manifest['reminders'],'verified_mega')
            self.assertFalse(any(str(CID+1) in x for x in z.namelist()))
            for item in manifest['files']:self.assertEqual(hashlib.sha256(z.read(item['path'])).hexdigest(),item['sha256'])
            p=self.root/'raw.db';p.write_bytes(z.read(f'chat_{CID}/finance.sqlite3'))
            with closing(sqlite3.connect(p)) as db:
                self.assertEqual(db.execute('SELECT COUNT(*) FROM critical_events').fetchone()[0],0)
                self.assertEqual(db.execute('SELECT COUNT(*) FROM daily_totals').fetchone()[0],0)
        self.assertEqual(restore.import_full(a,out),4);s=Storage(out)
        self.assertEqual(s.panel(CID)['operation_style'],7);self.assertIsNone(s.panel(CID)['message_id']);self.assertIsNone(s.state(CID,CID));self.assertIsNone(s.edit_prompt_id(CID,CID))
        self.assertEqual(ForwardStore(out,CID).get_setting(CID,'finance_mode'),'compact');self.assertTrue(s.verify_finance(CID)['ok'])
        self.assertEqual(json.loads((out/'reminders'/f'chat_{CID}.json').read_text())['events'][0]['event_id'],e['event_id'])
        self.assertEqual(self.s.panel(CID)['message_id'],444);self.assertEqual(self.s.edit_prompt_id(CID,CID),445)
        with self.assertRaises(FileExistsError):restore.import_full(a,out)
    def test_private_scope_and_future_module_registration(self):
        extra=self.s.root/f'chat_{CID}'/'future.sqlite3'
        with closing(sqlite3.connect(extra)) as db:db.execute('CREATE TABLE records(id INTEGER PRIMARY KEY, value TEXT)');db.execute("INSERT INTO records VALUES(1,'x')");db.commit()
        with self.assertRaisesRegex(restore.RestoreError,'Незарегистрированный'):restore.export_business(self.s.root,self.root/'bad.zip',[CID])
        with patch.dict(critical_sql.BUSINESS_TABLES,{'future':('records',)}):
            restore.export_business(self.s.root,self.root/'future.zip',[CID]);restore.import_full(self.root/'future.zip',self.root/'out')
            with closing(sqlite3.connect(self.root/'out'/f'chat_{CID}'/'future.sqlite3')) as db:self.assertEqual(db.execute('SELECT value FROM records').fetchone()[0],'x')
        extra.unlink()
        with patch.object(bot,'STORE',self.s),patch.object(bot,'TG') as tg,patch.object(bot,'MEGA',Mock(enabled=False)),patch.object(bot.reminders,'configured',return_value=False),patch.object(bot,'can_manage',side_effect=lambda c,u,t: c==-123 and u==CID):
            def capture(cid,name,path,**kwargs):
                self.assertEqual(cid,CID);self.assertTrue(name.endswith('.zip'))
                with zipfile.ZipFile(path) as z:self.assertEqual(json.loads(z.read('manifest.json'))['chat_ids'],[-123,CID])
            tg.send_document_from_path.side_effect=capture
            self.assertTrue(bot.export_business_archive(CID,CID));tg.send_document_from_path.assert_called_once()
            self.assertFalse(bot.export_business_archive(-123,CID));tg.send_document_from_path.assert_called_once()
    def test_configured_remote_failure_is_not_silent(self):
        with patch.object(bot,'STORE',self.s),patch.object(bot,'TG') as tg,patch.object(bot,'MEGA',Mock(enabled=False)),patch.object(bot.reminders,'configured',return_value=True):
            with self.assertRaises(restore.RestoreError):bot.export_business_archive(CID,CID)
            tg.send_document_from_path.assert_not_called()

if __name__=='__main__':unittest.main()
