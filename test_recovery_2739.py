import gzip
import json
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path
from contextlib import closing
from storage import Storage
from finance_parser import Transaction
from critical_recovery import replay_one
import test_recovery_gap_2715 as gap


class RecoveryCurrencyHistory(gap.GapRecovery):
    # Inherited fixtures and archive tests also exercise the fixed replay.
    def test_edit_across_archived_gap(self):
        self.add('base',100);a=self.snap(1)
        self.s.edit_transaction_by_key(self.cid,'base',Transaction(250,'ARS','edited',False))
        self.m.flush_critical_once();old=next(self.active.glob('*.gz'))
        b=self.snap(2)
        self.s.edit_transaction_by_key(self.cid,'base',Transaction(350,'ARS','edited again',False))
        self.m.flush_critical_once();self.archive.mkdir(parents=True,exist_ok=True);old.rename(self.archive/old.name)
        shutil.rmtree(self.remote/b);(self.remote/'archive'/a).rename(self.remote/a)
        _,result=self.cold();self.assertEqual(result['stamp'],a)
        s=Storage(self.local);self.assertEqual(s.transaction_by_key(self.cid,'base')['amount_minor'],350)
        with closing(s.connect(self.cid)) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM ledger').fetchone()[0],1)
            self.assertEqual(db.execute("SELECT balance_minor FROM currency_balances WHERE currency='ARS'").fetchone()[0],350)
            self.assertEqual(db.execute('PRAGMA integrity_check').fetchone()[0],'ok')


class ReplayTests(unittest.TestCase):
    def test_old_trigger_migrates_and_currency_change_delete_survives(self):
        with tempfile.TemporaryDirectory() as t:
            root=Path(t);store=Storage(root/'live');cid=11
            store.add_transaction(cid,'base','2026-11-25',Transaction(100,'ARS','base',False),1)
            src=store._file(cid);dest=root/'snapshot.sqlite3'
            with closing(store.connect(cid)) as db:
                # Recreate the exact trigger present in old backups.
                for suffix,event in [('ai','INSERT'),('au','UPDATE OF currency')]:
                    db.execute(f'DROP TRIGGER history_ledger_{suffix}')
                    db.execute(f'CREATE TRIGGER history_ledger_{suffix} AFTER {event} ON ledger BEGIN INSERT OR IGNORE INTO currency_history(currency) VALUES(NEW.currency); END')
                from critical_recovery import seq_checkpoint
                cursor=seq_checkpoint(db)
                with closing(sqlite3.connect(dest)) as out:db.backup(out)
            store.edit_transaction_by_key(cid,'base',Transaction(200,'USD','edit',False))
            store.edit_transaction_by_key(cid,'base',Transaction(300,'USD','edit again',False))
            store.delete_transaction_by_key(cid,'base')
            with closing(store.connect(cid)) as db:
                events=[dict(seq=r[0],table=r[1],action=r[2],key=json.loads(r[3]),row=json.loads(r[4])) for r in db.execute('SELECT id,table_name,action,key_json,row_json FROM critical_events WHERE id>? ORDER BY id',(cursor,))]
            tail=root/'tail.gz'
            with gzip.open(tail,'wt') as f:json.dump(dict(kind='pereprava_critical_rows_v1',chat_id=cid,module='finance',events=events),f)
            self.assertEqual(replay_one(dest,'finance',[tail]),len(events))
            self.assertEqual(replay_one(dest,'finance',[tail]),0)
            with closing(sqlite3.connect(dest)) as db:
                self.assertEqual(db.execute('SELECT COUNT(*) FROM ledger').fetchone()[0],0)
                self.assertEqual(db.execute('SELECT currency,balance_minor FROM currency_balances ORDER BY currency').fetchall(),[('ARS',0),('USD',0)])
                self.assertIn('ON CONFLICT(currency) DO NOTHING',db.execute("SELECT sql FROM sqlite_master WHERE name='history_ledger_au'").fetchone()[0])
                self.assertEqual(db.execute('PRAGMA integrity_check').fetchone()[0],'ok')
