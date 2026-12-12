import tempfile, subprocess, unittest, os
from pathlib import Path
from unittest.mock import patch
from mega_cmd import MegaCMD, MegaCMDStartError
from mega_backup import MegaSnapshots

GUEST=subprocess.CalledProcessError(199,['mega-whoami'],stderr=b'MEGACMD_NOT_LOGGED_IN')
IDENTITY=b'Account e-mail: secret-email@example.invalid\n'

class Startup(unittest.TestCase):
    def make(self,env=None):
        c=MegaCMD(dict(os.environ,**(env or {})),'secret-email@example.invalid','super-secret-password')
        self.addCleanup(c.close);return c
    def test_separate_stages(self):
        c=self.make({'MEGACMD_LOGIN_TIMEOUT':'240'})
        with patch.object(c,'_exec',side_effect=[b'',GUEST,b'',IDENTITY,b'']) as run:
            c.ensure_started();c.ensure_started()
            self.assertEqual([x.args[0] for x in run.call_args_list],['version','whoami','login','whoami'])
            self.assertIsNone(run.call_args_list[2].args[2])
            self.assertTrue(c.status()['running']);self.assertEqual(c.starts,1)
            c.close()
    def test_login_timeout_private_diagnostics(self):
        c=self.make();log=Path(c.home.name)/'.megaCmd';log.mkdir()
        (log/'megacmdserver.log').write_text('request (FETCH_NODES) started super-secret-password')
        err=subprocess.TimeoutExpired(['mega-login','super-secret-password'],120,output=b'super-secret-password')
        with patch.object(c,'_exec',side_effect=[b'',GUEST,err,b'']) as run:
            with self.assertLogs('finance26.mega.cmd',level='INFO') as lines:
                with self.assertRaisesRegex(MegaCMDStartError,'MEGACMD_LOGIN_TIMEOUT:FETCH_NODES_OBSERVED'):c.ensure_started()
            self.assertNotIn('super-secret-password',str(lines.output));self.assertFalse(c.status()['running']);c.close()
    def test_server_timeout_does_not_login(self):
        c=self.make()
        with patch.object(c,'_exec',side_effect=[subprocess.TimeoutExpired(['mega-version'],25),b'']) as run:
            with self.assertRaisesRegex(MegaCMDStartError,'MEGACMD_SERVER_TIMEOUT'):c.ensure_started()
            self.assertEqual([x.args[0] for x in run.call_args_list],['version']);c.close()
    def test_session_login_no_password(self):
        c=self.make();c.session='private-session'
        with patch.object(c,'_exec',side_effect=[b'',GUEST,b'',IDENTITY,b'']) as run:
            c.ensure_started();self.assertEqual(run.call_args_list[2].args[1],['private-session']);c.close()
    def test_failed_setup_does_not_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            m=MegaSnapshots(Path(tmp),environ={'MEGA_ENABLED':'1','MEGA_TRANSPORT':'megacmd','MEGA_BACKUP_DIR_mini':'bot','MEGA_EMAIL':'x','MEGA_PASSWORD':'y'})
            with patch('mega_backup.MegaCMD') as c:
                c.return_value.ensure_started.side_effect=MegaCMDStartError('MEGACMD_LOGIN_TIMEOUT:DNS_FAILURE')
                with self.assertRaisesRegex(RuntimeError,'MEGACMD_LOGIN_TIMEOUT:DNS_FAILURE'):m._setup()
                self.assertIs(m._rc,c.return_value);self.assertIsNone(m._rclone_env);c.return_value.close.assert_not_called()
    def test_labels(self):
        self.assertEqual(MegaCMD._diagnostic('Two-factor authentication required'),'MFA_REQUIRED_OR_REJECTED')
        self.assertEqual(MegaCMD._diagnostic('Could not resolve host'),'DNS_FAILURE')
        self.assertEqual(MegaCMD._diagnostic('SSL error'),'TLS_FAILURE')
        self.assertEqual(MegaCMD._diagnostic('invalid session'),'CREDENTIALS_OR_SESSION_REJECTED')
