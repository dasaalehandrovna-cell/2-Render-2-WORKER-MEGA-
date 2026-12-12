import os, shutil, tempfile, unittest
from pathlib import Path
from unittest.mock import Mock, patch
from mega_backup import MegaSnapshots
from mega_cmd import MegaCMDStartError
from mega_restore_v275 import restore_from_mega
from test_mega_cmd_2713 import FakeCMD
from test_boot_2718 import ENV
from finance_parser import Transaction
from storage import Storage

TIMEOUT='MEGACMD_LOGIN_TIMEOUT:FETCH_NODES_OBSERVED'

class TimeoutFallback(unittest.TestCase):
    def test_allowlisted_timeouts_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            for reason in (TIMEOUT, 'MEGACMD_SERVER_TIMEOUT:LOCAL_SERVER_OR_IPC',
                           'MEGACMD_SESSION_CHECK_TIMEOUT:NO_SPECIFIC_VENDOR_REASON'):
                m=MegaSnapshots(tmp,environ=ENV)
                self.assertTrue(m.switch_boot_to_rcd(reason))
                self.assertEqual(m.boot_fallback_reason,reason)
                self.assertEqual(m.transport,'rcd');self.assertEqual(m.requested_transport,'megacmd')
                self.assertTrue(m._require_existing_snapshot)
                self.assertFalse(m.switch_boot_to_rcd(reason))
            for reason in ('MEGACMD_LOGIN_TIMEOUT:MFA_REQUIRED_OR_REJECTED',
                           'MEGACMD_LOGIN_TIMEOUT:CREDENTIALS_OR_SESSION_REJECTED',
                           'MEGACMD_LOGIN_TIMEOUT:TLS_FAILURE', 'MEGACMD_LOGIN_TIMEOUT:RATE_LIMIT_OR_RETRY',
                           'MEGACMD_LOGIN_FAILED:FETCH_NODES_OBSERVED', 'MEGA_CRITICAL_SNAPSHOT_GAP'):
                m=MegaSnapshots(tmp,environ=ENV)
                self.assertFalse(m.switch_boot_to_rcd(reason));self.assertEqual(m.transport,'megacmd')
            for env in (dict(ENV,MEGA_BOOT_RCD_FALLBACK='0'),dict(ENV,MEGA_ENABLED='0'),
                        dict(ENV,MEGA_PASSWORD='',MEGACMD_SESSION='test')):
                self.assertFalse(MegaSnapshots(tmp,environ=env).switch_boot_to_rcd(TIMEOUT))
            m=MegaSnapshots(tmp,environ=ENV);m.critical_worker=Mock()
            self.assertFalse(m.switch_boot_to_rcd(TIMEOUT))

    def test_login_timeout_to_http_rcd_restore(self):
        import bot
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);data=root/'data';cloud=root/'fake_cloud';cloud.mkdir()
            env=dict(ENV, HOME=str(root),PATH=os.environ['PATH'],RCLONE_BIN=str(Path(__file__).with_name('fake_rcd_2711.py')))
            c=FakeCMD(cloud);self.addCleanup(c.close)
            seed=MegaSnapshots(data,environ=env);seed._rc=c;seed._rclone_env=c.env
            store=Storage(data);store.add_transaction(12345,'before','2026-11-25',Transaction(10,'ARS','before',False),1)
            seed.snapshot();store.add_transaction(12345,'after','2026-11-25',Transaction(20,'ARS','after',False),2);seed.flush_critical_once();shutil.rmtree(data)
            m=MegaSnapshots(data,environ=env);m.start=Mock(return_value=True)
            status={'state':'starting','attempt':0,'reason':'','retry_seconds':0}
            with patch('mega_backup.MegaCMD') as bad, patch.object(bot,'MEGA',m),patch.object(bot,'BOOT_RECOVERY_STATUS',status),patch.object(bot,'BOOT_READY',Mock()),patch.object(bot,'PEER',Mock()),patch.object(bot.threading,'Thread'):
                bad.return_value.ensure_started.side_effect=MegaCMDStartError(TIMEOUT)
                try:
                    bot._recovery_bootstrap()
                    bad.return_value.close.assert_called_once();bot.BOOT_READY.set.assert_called_once()
                    self.assertEqual(status['state'],'ready');self.assertEqual(m.boot_fallback_reason,TIMEOUT)
                    self.assertEqual(m.transport,'rcd');m.start.assert_called_once()
                    self.assertEqual(Storage(data).transaction_by_key(12345,'after')['amount_minor'],20)
                finally:
                    if m._rc:m._rc.close()

if __name__=='__main__':unittest.main()
