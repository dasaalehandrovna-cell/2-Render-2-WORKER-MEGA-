import gzip,json,shutil,sqlite3,tempfile,unittest
from datetime import datetime,timezone
from pathlib import Path
from unittest.mock import patch
from test_mega_cmd_2713 import FakeCMD
from finance_parser import Transaction
from mega_backup import MegaSnapshots
from mega_restore_v275 import restore_from_mega,ColdRestoreError,_checkpoint
from storage import Storage
from critical_recovery import seq_checkpoint

class GapRecovery(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name);self.cloud=self.root/'cloud';self.cloud.mkdir();self.local=self.root/'data'
        self.client=FakeCMD(self.cloud);self.addCleanup(self.client.close)
        self.env={'MEGA_ENABLED':'1','MEGA_TRANSPORT':'megacmd','MEGA_BACKUP_DIR_mini':'bot','MEGA_EMAIL':'test','MEGA_PASSWORD':'test'}
        self.m=self.new();self.s=Storage(self.local);self.cid=12345
        self.remote=self.cloud/'bot/finance_2_6';self.active=self.remote/'critical_v2/chat_12345/finance/active';self.archive=self.active.parent/'archive'
    def new(self):
        m=MegaSnapshots(self.local,environ=self.env);m._rc=self.client;m._rclone_env=self.client.env;return m
    def add(self,key,n):self.s.add_transaction(self.cid,key,'2026-11-25',Transaction(n,'ARS',key,False),n or 1)
    def snap(self,second):
        with patch('mega_backup.datetime',wraps=datetime) as d:
            d.now.return_value=datetime(2026,11,25,2,0,second,tzinfo=timezone.utc)
            self.m.snapshot()
        return self.m._active_stamp
    def chain(self):
        self.add('base',100);a=self.snap(1)
        self.add('bridge',200);self.m.flush_critical_once();old=next(self.active.glob('*.gz'))
        b=self.snap(2);self.add('tail',300);self.m.flush_critical_once()
        self.archive.mkdir(parents=True,exist_ok=True);old.rename(self.archive/old.name)
        return a,b
    def cold(self):
        shutil.rmtree(self.local);m=self.new();return m,restore_from_mega(m)
    def check_all(self):
        self.assertEqual([Storage(self.local).transaction_by_key(self.cid,k)['amount_minor'] for k in ('base','bridge','tail')],[100,200,300])
    def test_gap_bridge_from_archived_tail(self):
        a,b=self.chain();shutil.rmtree(self.remote/b);(self.remote/'archive'/a).rename(self.remote/a)
        m,r=self.cold();self.assertEqual(r['stamp'],a);self.assertEqual(r['critical_applied'],2);self.check_all()
    def test_legacy_overlap_bridges_two_new_generations(self):
        # Reproduce mixed pre-2.7.5 and cumulative archive formats. Older
        # snapshot seq=1, active base=3 and an overlapping v1 batch 2..3.
        self.add('base',100);a=self.snap(1)
        self.add('bridge',200);self.m.flush_critical_once()
        b=self.snap(2)
        self.add('middle',250);self.m.flush_critical_once()
        # Old-format envelope overlaps the v2 intermediate file, with UTC.
        old=sorted(self.active.glob('*.gz'))[-1]
        with gzip.open(old,'rt') as f:intermediate=json.load(f)
        old_first=sorted(self.active.glob('*.gz'))[0]
        with gzip.open(old_first,'rt') as f:first=json.load(f)
        events=[dict(ev,utc='2026-11-25 00:00:00') for ev in first['events']+intermediate['events']]
        legacy=self.remote/'critical/chat_12345/finance';legacy.mkdir(parents=True)
        with gzip.open(legacy/f"{events[0]['seq']:012d}-{events[-1]['seq']:012d}.json.gz",'wt') as f:
            json.dump({'kind':'pereprava_critical_rows_v1','chat_id':self.cid,'module':'finance','events':events},f)
        # Leave only the intermediate archive; v1 is needed for the first gap.
        old_first.unlink();self.archive.mkdir(parents=True,exist_ok=True);old.rename(self.archive/old.name)
        c=self.snap(3);self.add('tail',300);self.m.flush_critical_once()
        shutil.rmtree(self.remote/c);shutil.rmtree(self.remote/'archive'/b)
        (self.remote/'archive'/a).rename(self.remote/a)
        m,r=self.cold();self.assertEqual(r['stamp'],a);self.assertEqual(r['critical_applied'],3)
        self.check_all();self.assertEqual(Storage(self.local).transaction_by_key(self.cid,'middle')['amount_minor'],250)
    def test_missing_gap_fails_closed(self):
        a,b=self.chain();shutil.rmtree(self.remote/b);(self.remote/'archive'/a).rename(self.remote/a);shutil.rmtree(self.archive)
        shutil.rmtree(self.local);m=self.new()
        with self.assertRaisesRegex(ColdRestoreError,'MEGA_NO_RECOVERABLE_SNAPSHOT'):restore_from_mega(m)
        self.assertFalse(any(self.local.glob('chat_*/*.sqlite3')));self.assertEqual(m._published_seq,{})
    def test_newest_archived_snapshot_is_found(self):
        a,b=self.chain();(self.remote/b).rename(self.remote/'archive'/b);(self.remote/'archive'/a).rename(self.remote/a)
        m,r=self.cold();self.assertEqual(r['stamp'],b);self.assertEqual(r['critical_applied'],1);self.assertEqual(m._active_stamp,'');self.check_all()
    def test_corrupt_newer_fallback_recovers_through_archived_tail(self):
        a,b=self.chain();(self.remote/b/'chat_12345/finance.sqlite3.gz').write_bytes(b'broken')
        m,r=self.cold();self.assertEqual(r['stamp'],a);self.check_all()
    def test_no_base_but_critical_exists_is_not_fresh(self):
        a,b=self.chain();shutil.rmtree(self.remote/b);shutil.rmtree(self.remote/'archive');shutil.rmtree(self.local)
        with self.assertRaisesRegex(ColdRestoreError,'MEGA_CRITICAL_WITHOUT_SNAPSHOT'):restore_from_mega(self.new())
    def test_archive_does_not_move_newer_snapshot(self):
        a,b=self.chain();(self.remote/'archive'/a).rename(self.remote/a)
        self.m._archive_previous_snapshots(a)
        self.assertTrue((self.remote/b).is_dir())
    def test_sequence_rows_max(self):
        self.add('base',100);path=self.local/'chat_12345/finance.sqlite3'
        with sqlite3.connect(path) as db:
            db.execute("INSERT INTO sqlite_sequence(name,seq) VALUES('critical_events',99)")
            self.assertEqual(seq_checkpoint(db),99)
        self.assertEqual(_checkpoint(path),99)
    def test_wrong_manifest_checkpoint_refused(self):
        self.add('base',100);a=self.snap(1);p=self.remote/a/'manifest.json';o=json.loads(p.read_text());next(x for x in o['files'] if x['path'].endswith('/finance.sqlite3.gz'))['checkpoint']+=1;p.write_text(json.dumps(o));shutil.rmtree(self.local)
        with self.assertRaisesRegex(ColdRestoreError,'MEGA_NO_RECOVERABLE_SNAPSHOT'):restore_from_mega(self.new())

if __name__=='__main__':unittest.main()
