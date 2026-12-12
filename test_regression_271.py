import csv
import gzip
import io
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from storage import Storage
from finance_business import parse_financial_message
from finance_parser import Transaction
import restore
from mega_backup import MegaSnapshots, MegaUploadError

class FinanceTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.store=Storage(self.root)
        self.cid=123456

    def _rows(self):
        db=self.store.connect(self.cid)
        try:return [dict(x) for x in db.execute('SELECT uid,amount_minor,currency,note,category_id,category_manual FROM ledger ORDER BY id')]
        finally:db.close()

    def test_restore_categories_all_currencies_and_backfill(self):
        bread=self.store.save_category_details(self.cid,'ARS','Питание','хлеб, продукты')
        coffee=self.store.save_category_details(self.cid,'USD','Кофе','coffee')
        self.store.add_transaction(self.cid,'existing','2026-11-20',Transaction(-10000,'USD','coffee latte',False),4)
        # Make an existing row unassigned to simulate old restore error.
        db=self.store.connect(self.cid)
        try:db.execute('UPDATE ledger SET category_id=NULL WHERE event_key=?',('existing',))
        finally:db.close()
        path=self.root/'restore.csv'
        with path.open('w',newline='',encoding='utf-8') as f:
            writer=csv.DictWriter(f,fieldnames=['uid','event_key','day_key','currency','amount_minor','note'])
            writer.writeheader()
            writer.writerow(dict(uid='u1',event_key='e1',day_key='2026-11-21',currency='ARS',amount_minor=-120000,note='купил хлеб'))
            writer.writerow(dict(uid='u2',event_key='e2',day_key='2026-11-21',currency='USD',amount_minor=-400,note='coffee'))
            writer.writerow(dict(uid='u3',event_key='e3',day_key='2026-11-21',currency='ARS',amount_minor=5000,note='возврат'))
        result=restore.perform(self.store,path,'csv',self.cid,False)
        self.assertEqual(result['inserted'],3)
        self.assertEqual(result['categorized'],3)
        rows=self._rows()
        self.assertEqual({r['event_key'] if 'event_key' in r else r['uid']: r['category_id'] for r in rows}['u1'],bread)
        self.assertEqual({r['uid']:r['category_id'] for r in rows}['u2'],coffee)
        self.assertIsNone({r['uid']:r['category_id'] for r in rows}['u3'])
        self.assertEqual(restore.perform(self.store,path,'csv',self.cid,False)['inserted'],0)
        self.assertEqual(restore.perform(self.store,path,'csv',self.cid,False)['categorized'],0)
        self.assertEqual(self.store.summary(self.cid,'2026-11-21','ARS')['expense'],120000)


    def test_restore_sqlite_with_currency_article_keywords(self):
        source=Storage(self.root/'source')
        target=Storage(self.root/'target')
        source.save_category_details(self.cid,'ARS','Еда','хлеб')
        source.save_category_details(self.cid,'USD','Покупки','coffee')
        source.add_transaction(self.cid,'a1','2026-11-21',Transaction(-12300,'ARS','хлеб магазин',False),1)
        source.add_transaction(self.cid,'u1','2026-11-21',Transaction(-24600,'USD','coffee beans',False),2)
        db=source.connect(self.cid)
        try:
            db.execute('UPDATE ledger SET category_id=NULL,category_manual=0')
            archive=self.root/'source_finance.sqlite3'
            with sqlite3.connect(archive) as snapshot:db.backup(snapshot)
        finally:db.close()
        result=restore.perform(target,archive,'sqlite',self.cid,False)
        self.assertEqual(result['inserted'],2)
        self.assertEqual(result['categorized'],2)
        db=target.connect(self.cid)
        try:
            pairs=db.execute("""SELECT l.currency,c.name FROM ledger l
                       LEFT JOIN categories c ON l.category_id=c.id ORDER BY l.currency""").fetchall()
            self.assertEqual([(r[0],r[1]) for r in pairs], [('ARS','Еда'),('USD','Покупки')])
            self.assertEqual(db.execute('SELECT SUM(amount_minor) FROM ledger').fetchone()[0],-36900)
        finally:db.close()

    def test_manual_mega_retry_overrides_network_backoff(self):
        mega=MegaSnapshots(self.root,environ={'MEGA_ENABLED':'1','MEGA_BACKUP_DIR_mini':'/test-backups'})
        class Worker:
            def is_alive(self):return True
        mega._rclone_env={'PATH':'/usr/bin'}
        mega._worker=Worker()
        mega.next_retry=123456789.0
        self.assertTrue(mega.snapshot_now())
        self.assertEqual(mega.next_retry,0.0)
        self.assertTrue(mega.urgent_snapshot.is_set())

    def test_manual_uncategorized_survives_restore(self):
        self.store.save_category_details(self.cid,'ARS','Питание','хлеб')
        self.store.add_transaction(self.cid,'manual','2026-11-21',Transaction(-100,'ARS','хлеб',False),1)
        uid=self._rows()[0]['uid']
        self.store.assign_category(self.cid,uid,'ARS',None)
        path=self.root/'records.csv'
        path.write_text('uid,event_key,day_key,currency,amount_minor,note\nother,other,2026-11-21,ARS,-200,вода\n')
        restore.perform(self.store,path,'csv',self.cid,False)
        self.assertIsNone(self._rows()[0]['category_id'])

    def test_day_movements_and_large_description(self):
        for k in range(12):
            self.store.add_transaction(self.cid,f'evt{k}','2026-11-23',Transaction(-(k+1)*100,'ARS',f'тест_{k}',False),k+1)
        rows,more=self.store.day_movements(self.cid,'2026-11-23','ARS')
        self.assertEqual(len(rows),12)
        self.assertFalse(more)
        self.assertEqual(rows[0]['month_number'],12)
        import ui
        text,markup,code=ui.dashboard(self.store,self.cid,'2026-11-23','ARS')
        self.assertIn('тест_0',text)
        self.assertIn('тест_11',text)
        self.assertNotIn('Операции ▶️',str(markup))
        self.assertLess(len(text),4096)

    def test_embedded_number(self):
        cases={'🍞-1200ARSхлеб':(-120000,'ARS'), 'расход1000продукты':(-100000,'ARS'),
               'тест1234тест':(-123400,'ARS'),'доход+2000USDзаказ':(200000,'USD'),
               'чек:($1.234,56)':(-123456,'USD'),'1000$еда':(-100000,'USD')}
        for value,(minor,currency) in cases.items():
            parsed=parse_financial_message(value)
            self.assertEqual((parsed[0].amount_minor,parsed[0].currency),(minor,currency),value)
        for value, minor, note_tail in (
            ('https://example.com/a123',-12300,'https://example.com/a'),
            ('расход 50 и 70 рублей',-5000,'70 рублей'),
            ('2026-11-23',-202600,'-11-23')):
            parsed=parse_financial_message(value)
            self.assertEqual(parsed[0].amount_minor,minor)
            self.assertIn(note_tail,parsed[0].note)

    def test_mega_snapshot_requires_connection(self):
        mega=MegaSnapshots(self.root,environ={'MEGA_ENABLED':'1','MEGA_BACKUP_DIR_mini':'/test-backups','MEGA_EMAIL':'u@example.com','MEGA_PASSWORD':'p'})
        self.assertFalse(mega.snapshot_now())
        mega.browser_dir='finance_2_6'
        mega._rclone_env={'PATH':'/usr/bin'}
        class R:
            stdout=json.dumps([{'Path':'archive','IsDir':True},{'Path':'finance.sqlite3.gz','IsDir':False,'Size':300,'ModTime':'2026-11-23T00:00:00Z'}])
        with patch('mega_backup.subprocess.run',return_value=R()) as mocked:
            res=mega.list_remote_files()
            self.assertEqual(len(res),2)
            self.assertIn('finance_2_6',mocked.call_args.args[0][-1])

if __name__=='__main__':unittest.main()
