"""2.7.3 regression suite: first number, zero ledger, legacy migration, MEGA path."""
import csv
import sqlite3
import tempfile
import unittest
from pathlib import Path
from finance_business import parse_financial_message, parse_saved_finance, canonical_finance_text
from finance_parser import Transaction
from storage import Storage
import restore
import ui

class Parser273Tests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.cid=198765

    def test_first_number_anywhere_and_all_remaining_numbers_are_note(self):
        examples={
          'это 1:(прр':(100,'это :(прр'),
          'это 01 поо&)) 45':(100,'это поо&)) 45'),
          'это 1 пр))566':(100,'это пр))566'),
          'это просп 1':(100,'это просп'),
          'пр))566 и 777':(56600,'пр)) и 777'),
          'abcdef1+(333)!!!':(100,'abcdef+(333)!!!'),
          '1a2b3':(100,'a2b3'),
          '2026-11-23':(202600,'-11-23'),
          ' 0 ещё 45':(0,'ещё 45'),
          '000 ещё 7':(0,'ещё 7'),
          '0.00!!!123':(0,'!!!123'),
          '1:234':(100,':234'),
          '1,25:456':(125,':456'),
          '1.234,56; 200':(123456,'; 200'),
          'встреча 1\nследующая 2':(100,'встреча 1\nследующая 2'),
        }
        for raw,(minor,note) in examples.items():
            txs=parse_financial_message(raw)
            self.assertEqual(len(txs),1,raw)
            self.assertEqual(abs(txs[0].amount_minor),minor,raw)
            if raw=='встреча 1\nследующая 2':
                self.assertIn('следующая 2',txs[0].note)
            else:self.assertEqual(txs[0].note,note,raw)

    def test_no_digit_and_command_are_not_finance(self):
        for raw in ('только слова 🤖','знаки +()!?','$','/start 2',''):
            self.assertEqual(parse_financial_message(raw),(),raw)

    def test_sign_currency_and_zero(self):
        checks={
          '+12.50 USD деньги':(1250,'USD'),
          '-1000 ARS магазин':(-100000,'ARS'),
          'доход 1 потом 56':(100,'ARS'),
          'доход+2000USDзаказ':(200000,'USD'),
          '0':(0,'ARS'),
          '0 USD':(0,'USD'),
          'чек:($1.234,56)':(-123456,'USD'),
        }
        for raw,expected in checks.items():
            parsed=parse_financial_message(raw)
            self.assertEqual((parsed[0].amount_minor,parsed[0].currency),expected,raw)
        self.assertEqual(parse_financial_message('просп 1',default_currency='UYU')[0].currency,'UYU')

    def test_queued_finance_roundtrip_keeps_old_multi_currency(self):
        transactions=(Transaction(-10000,'ARS','обед 5',False),
                      Transaction(2000,'USD','возврат 3',False),
                      Transaction(0,'ARS','ноль',False))
        durable=canonical_finance_text(transactions)
        self.assertEqual(parse_saved_finance(durable),transactions)
        # The same text sent as a NEW user message obeys the single-first rule.
        self.assertEqual(len(parse_financial_message(durable)),1)

    def test_zero_stored_editable_day_view_and_idempotent(self):
        store=Storage(self.root)
        zero=parse_financial_message('это 0(()123')[0]
        created,id1=store.add_transaction(self.cid,'event0','2026-11-23',zero,100)
        self.assertTrue(created)
        self.assertFalse(store.add_transaction(self.cid,'event0','2026-11-23',zero,100)[0])
        rec=store.transaction_by_id(self.cid,id1)
        self.assertEqual(rec['amount_minor'],0)
        text,_,_=ui.dashboard(store,self.cid,'2026-11-23','ARS')
        self.assertIn('⚪',text)
        self.assertIn('123',text)
        self.assertIsNotNone(store.edit_transaction_by_uid(self.cid,rec['uid'],Transaction(0,'ARS','исправлено 456',False)))
        self.assertEqual(store.transaction_by_id(self.cid,id1)['note'],'исправлено 456')
        self.assertEqual(store.summary(self.cid,'2026-11-23','ARS')['chat_balance'],0)

    def test_restore_csv_zero_to_regular_ledger(self):
        store=Storage(self.root)
        path=self.root/'zerobackup.csv'
        with path.open('w',encoding='utf-8',newline='') as fp:
            w=csv.DictWriter(fp,fieldnames=['uid','event_key','day_key','amount_minor','currency','note'])
            w.writeheader();w.writerow({'uid':'zero','event_key':'zeroevt','day_key':'2026-11-23',
                                        'amount_minor':0,'currency':'ARS','note':'нулевое восстановление'})
        result=restore.perform(store,path,'csv',self.cid,False)
        self.assertEqual(result['zero'],1)
        self.assertEqual(result['inserted'],0)
        self.assertEqual(restore.perform(store,path,'csv',self.cid,False)['zero'],0)
        self.assertEqual(store.transaction_by_key(self.cid,'zeroevt')['note'],'нулевое восстановление')

    def _make_legacy_sqlite(self):
        directory=self.root/f'chat_{self.cid}'
        directory.mkdir(parents=True)
        source=directory/'finance.sqlite3'
        with sqlite3.connect(source) as db:
            db.executescript('''
            CREATE TABLE categories (id INTEGER PRIMARY KEY, name TEXT, currency TEXT);
            INSERT INTO categories VALUES(3,'Еда','ARS');
            CREATE TABLE ledger (
                id INTEGER PRIMARY KEY AUTOINCREMENT, uid TEXT NOT NULL UNIQUE,
                event_key TEXT NOT NULL UNIQUE, day_key TEXT NOT NULL,
                amount_minor INTEGER NOT NULL CHECK (amount_minor != 0),
                currency TEXT NOT NULL, note TEXT NOT NULL DEFAULT '',
                category_id INTEGER REFERENCES categories(id) ON DELETE SET NULL,
                ambiguous INTEGER NOT NULL DEFAULT 0,source_message_id INTEGER NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                origin_chat_id INTEGER,origin_uid TEXT NOT NULL DEFAULT '',
                revision INTEGER NOT NULL DEFAULT 1,category_manual INTEGER NOT NULL DEFAULT 0);
            CREATE INDEX legacy_extra_idx ON ledger(note,id);
            INSERT INTO ledger (id,uid,event_key,day_key,amount_minor,currency,note,source_message_id,category_id)
              VALUES(12,'old-uid','old-event','2026-11-20',-12300,'ARS','хлеб',88,3);
            UPDATE sqlite_sequence SET seq=77 WHERE name='ledger';
            CREATE TABLE restore_zero_entries(uid TEXT PRIMARY KEY,event_key TEXT UNIQUE NOT NULL,
                day_key TEXT NOT NULL,currency TEXT NOT NULL,note TEXT NOT NULL,
                source_message_id INTEGER NOT NULL DEFAULT 0,created_at TEXT NOT NULL);
            INSERT INTO restore_zero_entries VALUES('legacy-zero','legacy-zero-event','2026-11-20',
                'ARS','old zero entry',9,'2026-11-20 00:00:00');
            CREATE TABLE critical_events(id INTEGER PRIMARY KEY AUTOINCREMENT,
                table_name TEXT,action TEXT,key_json TEXT,row_json TEXT,recorded_at TEXT);
            INSERT INTO critical_events(table_name,action,key_json,row_json,recorded_at)
                VALUES('ledger','INSERT','{}','{}','2026-11-20 00:00:00');
            ''')
        return source

    def test_legacy_sqlite_backup_restores_old_zero_entries(self):
        archive=self._make_legacy_sqlite()
        destination=Storage(self.root/'destination')
        before=restore.inspect(archive,'sqlite',self.cid,False)
        self.assertEqual(before['records'],2)
        self.assertEqual(before['zero_records'],1)
        result=restore.perform(destination,archive,'sqlite',self.cid,False)
        self.assertEqual((result['inserted'],result['zero']),(1,1))
        self.assertEqual(destination.transaction_by_key(self.cid,'legacy-zero-event')['amount_minor'],0)
        self.assertEqual(restore.perform(destination,archive,'sqlite',self.cid,False)['zero'],0)

    def test_legacy_database_migrates_without_loss_and_preserves_events(self):
        source=self._make_legacy_sqlite()
        store=Storage(self.root)
        old=store.transaction_by_key(self.cid,'old-event')
        self.assertEqual((old['id'],old['uid'],old['amount_minor'],old['category_id']),
                         (12,'old-uid',-12300,3))
        zero=store.transaction_by_key(self.cid,'legacy-zero-event')
        self.assertIsNotNone(zero)
        self.assertEqual(zero['amount_minor'],0)
        db=store.connect(self.cid)
        try:
            self.assertEqual(db.execute('PRAGMA quick_check').fetchone()[0],'ok')
            self.assertFalse(db.execute('PRAGMA foreign_key_check').fetchall())
            self.assertEqual(db.execute('SELECT COUNT(*) FROM ledger').fetchone()[0],2)
            self.assertEqual(db.execute('SELECT MIN(id) FROM ledger').fetchone()[0],12)
            self.assertGreaterEqual(db.execute("SELECT seq FROM sqlite_sequence WHERE name='ledger'").fetchone()[0],77)
            self.assertTrue(db.execute("SELECT 1 FROM sqlite_master WHERE name='legacy_extra_idx'").fetchone())
            self.assertFalse(db.execute("SELECT 1 FROM sqlite_master WHERE name='restore_zero_entries'").fetchone())
            self.assertGreaterEqual(db.execute('SELECT COUNT(*) FROM critical_events').fetchone()[0],1)
        finally:db.close()
        inserted,recid=store.add_transaction(self.cid,'new-zero','2026-11-23',
                                             Transaction(0,'ARS','ещё 0',False),201)
        self.assertTrue(inserted)
        self.assertGreater(recid,77)
        self.assertEqual(store.transaction_by_key(self.cid,'new-zero')['amount_minor'],0)
        # Upgrade is stable after a fresh instance with same on-disk DB.
        other=Storage(self.root)
        self.assertEqual(other.transaction_by_key(self.cid,'old-event')['uid'],'old-uid')
        self.assertEqual(other.transaction_by_key(self.cid,'new-zero')['amount_minor'],0)

if __name__=='__main__':unittest.main()
