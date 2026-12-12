import gzip, json, sqlite3, subprocess, tempfile, unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from critical_recovery import replay_one, CriticalReplayError, seq_checkpoint
from finance_parser import Transaction
from storage import Storage
from mega_cmd import MegaCMD
from mega_backup import _rclone_failure_category

class ReplayCompatibility(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory();self.addCleanup(t.cleanup);self.root=Path(t.name)
        self.store=Storage(self.root/'db');self.cid=12345
        self.store.add_transaction(self.cid,'base','2026-11-25',Transaction(100,'ARS','base',False),1)
        self.source=self.root/'db/chat_12345/finance.sqlite3';self.base=self.root/'base.sqlite3'
        with closing(sqlite3.connect(self.source)) as src, closing(sqlite3.connect(self.base)) as dst:src.backup(dst)
        self.store.add_transaction(self.cid,'tail','2026-11-25',Transaction(200,'ARS','tail',False),2)
        with closing(sqlite3.connect(self.source)) as db:
            self.events=[{'seq':i,'table':t,'action':a,'key':json.loads(k),'row':json.loads(r),'utc':u} for i,t,a,k,r,u in db.execute('SELECT id,table_name,action,key_json,row_json,recorded_at FROM critical_events ORDER BY id')]
        with closing(sqlite3.connect(self.base)) as db:self.cursor=seq_checkpoint(db)
        self.tail=[e for e in self.events if e['seq']>self.cursor];self.assertTrue(self.tail)
    def file(self,name,events,kind='pereprava_critical_rows_v1'):
        p=self.root/name
        with gzip.open(p,'wt') as f:json.dump({'kind':kind,'chat_id':self.cid,'module':'finance','events':events},f)
        return p
    def test_legacy_and_cumulative_overlap_different_utc(self):
        a=self.file('a.gz',self.events)
        b=self.file('b.gz',[{k:v for k,v in e.items() if k!='utc'} for e in self.tail],'pereprava_critical_cumulative_v2')
        self.assertEqual(replay_one(self.base,'finance',[a,b]),len(self.tail))
        with closing(sqlite3.connect(self.base)) as db:self.assertEqual(db.execute('select sum(amount_minor) from ledger').fetchone()[0],300)
    def test_prior_event_conflict_not_replayed(self):
        prior=[e for e in self.events if e['seq']<=self.cursor];self.assertTrue(prior)
        x=dict(prior[0],row=dict(prior[0]['row'],note='irrelevant old row'))
        with closing(sqlite3.connect(self.base)) as db:
            db.execute('DELETE FROM critical_events WHERE id<=?',(self.cursor,));db.commit()
        a=self.file('a.gz',self.events);b=self.file('b.gz',[x])
        self.assertEqual(replay_one(self.base,'finance',[a,b]),len(self.tail))
    def test_retained_snapshot_overlap_conflict_rejected(self):
        e=next(e for e in self.events if e['seq']<=self.cursor)
        x=dict(e,row=dict(e['row'],note='different lineage'))
        with self.assertRaisesRegex(CriticalReplayError,'SNAPSHOT_OVERLAP_CONFLICT'):
            replay_one(self.base,'finance',[self.file('x.gz',[x])])
    def test_real_new_conflict_rejected(self):
        a=self.file('a.gz',self.tail);e=self.tail[-1];b=self.file('b.gz',[dict(e,row=dict(e['row'],amount_minor=999))])
        with self.assertRaisesRegex(CriticalReplayError,'CONFLICTING_EVENT seq='):
            replay_one(self.base,'finance',[a,b])
        with closing(sqlite3.connect(self.base)) as db:self.assertEqual(db.execute('select sum(amount_minor) from ledger').fetchone()[0],100)
    def test_missing_sequence_reported(self):
        a=self.file('a.gz',[dict(self.tail[0],seq=self.cursor+2)])
        with self.assertRaisesRegex(CriticalReplayError,'MISSING_SEQUENCE.*expected='):
            replay_one(self.base,'finance',[a])

class CmdExitCodes(unittest.TestCase):
    def test_numeric_not_found(self):
        m=MegaCMD({},'email','pw');self.addCleanup(m.close)
        with patch('mega_cmd.subprocess.run',return_value=subprocess.CompletedProcess([],203,b'',b'')):
            with self.assertRaises(subprocess.CalledProcessError) as ctx:m._exec('ls',['/absent'],5)
        self.assertEqual(_rclone_failure_category(ctx.exception),'REMOTE_NOT_FOUND')
    def test_unknown_is_not_missing(self):
        m=MegaCMD({},'email','pw');self.addCleanup(m.close)
        with patch('mega_cmd.subprocess.run',return_value=subprocess.CompletedProcess([],197,b'',b'')):
            with self.assertRaises(subprocess.CalledProcessError) as ctx:m._exec('ls',['/unknown'],5)
        self.assertEqual(_rclone_failure_category(ctx.exception),'MEGACMD_OPERATION_FAILED')
    def test_invalid_listing_is_not_missing(self):
        m=MegaCMD({},'email','pw');self.addCleanup(m.close)
        with patch.object(m,'_exec',return_value=b'bad listing\n'):
            with self.assertRaises(subprocess.CalledProcessError) as ctx:m._list('/unknown',False,5)
        self.assertEqual(_rclone_failure_category(ctx.exception),'MEGACMD_LIST_FORMAT')
if __name__=='__main__':unittest.main()
