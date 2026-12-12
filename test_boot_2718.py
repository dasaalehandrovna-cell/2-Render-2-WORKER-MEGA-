import os, shutil, subprocess, tempfile, unittest
from pathlib import Path
from unittest.mock import patch, Mock
from mega_cmd import MegaCMD, MegaCMDListingError
from mega_backup import MegaSnapshots
from mega_restore_v275 import ColdRestoreError, restore_from_mega
from test_mega_cmd_2713 import FakeCMD
from test_mega_list_2717 import HEADER,FILE1
from finance_parser import Transaction
from storage import Storage

ENV={'MEGA_ENABLED':'1','MEGA_TRANSPORT':'megacmd','MEGA_BACKUP_DIR_mini':'bot','MEGA_EMAIL':'a','MEGA_PASSWORD':'b'}
REASON='MEGA_RESTORE_MEGACMD_LIST_FORMAT'
class BootFallback(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);self.data=self.root/'data';self.cloud=self.root/'fake_cloud';self.cloud.mkdir()
        self.client=FakeCMD(self.cloud);self.addCleanup(self.client.close)
    def new(self,env=ENV):
        m=MegaSnapshots(self.data,environ=env);m._rc=self.client;m._rclone_env=self.client.env;return m
    def test_exact_heading_and_unknown_row(self):
        r='/bot/archive'
        self.assertEqual(MegaCMD.parse_listing(b'/bot/archive/:\n'+HEADER+FILE1,handles=True,remote=r)[0]['Name'],'file.gz')
        for b in (b'/wrong/:\n'+HEADER+FILE1,HEADER+FILE1+b'unknown\n',b'',b'/bot/archive/:\n'):
            with self.assertRaises(MegaCMDListingError):MegaCMD.parse_listing(b,handles=True,remote=r)
    def test_fallback_closes_client_and_keeps_folder(self):
        m=self.new();old=m.remote_dir
        with patch.object(self.client,'close') as close:
            self.assertTrue(m.switch_boot_to_rcd(REASON));close.assert_called_once()
        self.assertEqual(m.transport,'rcd');self.assertEqual(m.requested_transport,'megacmd');self.assertEqual(m.remote_dir,old)
        self.assertIsNone(m._rc);self.assertIsNone(m._rclone_env);self.assertFalse(m.switch_boot_to_rcd(REASON))
    def test_no_switch_on_data_conflict_or_disabled_or_session_only(self):
        self.assertFalse(self.new().switch_boot_to_rcd('MEGA_CRITICAL_SNAPSHOT_GAP'))
        self.assertFalse(self.new().switch_boot_to_rcd('MEGA_RESTORE_MEGACMD_DUPLICATE_CONTENT_CONFLICT'))
        self.assertFalse(self.new(dict(ENV,MEGA_BOOT_RCD_FALLBACK='0')).switch_boot_to_rcd(REASON))
        self.assertFalse(self.new(dict(ENV,MEGA_PASSWORD='',MEGACMD_SESSION='secret')).switch_boot_to_rcd(REASON))
        m=self.new();m._worker=object();self.assertFalse(m.switch_boot_to_rcd(REASON))
    def test_fallback_must_not_initialize_empty_database(self):
        m=self.new();m._require_existing_snapshot=True
        with self.assertRaisesRegex(ColdRestoreError,'MEGA_FALLBACK_NO_EXISTING_SNAPSHOT'):restore_from_mega(m)
        self.assertFalse(self.data.exists())
    def test_restore_format_error_is_not_hidden_by_older_snapshots(self):
        m=self.new(dict(ENV, HOME=str(self.root),PATH=os.environ['PATH'],RCLONE_BIN=str(Path(__file__).with_name('fake_rcd_2711.py'))));s=Storage(self.data);s.add_transaction(12345,'before','2026-11-25',Transaction(10,'ARS','before',False),1)
        m.snapshot();s.add_transaction(12345,'after','2026-11-25',Transaction(20,'ARS','after',False),2);m.flush_critical_once();shutil.rmtree(self.data)
        m=self.new(dict(ENV, HOME=str(self.root),PATH=os.environ['PATH'],RCLONE_BIN=str(Path(__file__).with_name('fake_rcd_2711.py'))));original=self.client._exec
        def faulty(name,args,timeout):
            if name=='ls' and '/critical_v2/' in args[-1]:return HEADER+b'unknown-one-field\n'
            return original(name,args,timeout)
        with patch.object(self.client,'_exec',side_effect=faulty):
            with self.assertRaisesRegex(ColdRestoreError,REASON):restore_from_mega(m)
        self.assertFalse(self.data.exists())
        # Re-open the exact same remote using the HTTP RCD emulator.
        self.assertTrue(m.switch_boot_to_rcd(REASON));self.assertTrue(m._setup());self.addCleanup(m._rc.close)
        result=restore_from_mega(m);self.assertTrue(result['verified']);self.assertEqual(result['critical_applied'],1)
        self.assertEqual(Storage(self.data).transaction_by_key(12345,'after')['amount_minor'],20)
    def test_boot_switch_before_worker_start(self):
        import bot
        m=self.new();m._setup=Mock(return_value=True);m.start=Mock(return_value=True)
        status={'state':'starting','attempt':0,'reason':'','retry_seconds':0}
        with patch.object(bot,'MEGA',m),patch.object(bot,'BOOT_RECOVERY_STATUS',status),patch.object(bot,'BOOT_READY',Mock()),patch.object(bot,'PEER',Mock()),patch.object(bot.threading,'Thread'),patch.object(bot,'restore_from_mega',side_effect=[ColdRestoreError(REASON),{'count':1}]) as restore:
            bot._recovery_bootstrap();bot.BOOT_READY.set.assert_called_once()
        self.assertEqual(restore.call_count,2);m.start.assert_called_once();self.assertEqual(status['state'],'ready');self.assertEqual(m.transport,'rcd')
if __name__=='__main__':unittest.main()
