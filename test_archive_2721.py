import subprocess, tempfile, unittest
from pathlib import Path
from unittest.mock import patch
from test_mega_cmd_2713 import FakeCMD
from mega_cmd import MegaCMD

class Archive2721(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);self.client=FakeCMD(self.root);self.addCleanup(self.client.close)
        self.client.ensure_started();self.client.calls.clear()
        (self.root/'bot/active').mkdir(parents=True)
        (self.root/'bot/active/event.gz').write_bytes(b'financial data')
        self.src=self.root/'bot/active/event.gz';self.dst=self.root/'bot/archive/event.gz'
    def move(self):
        return self.client.run(['rclone','moveto','finance24:bot/active/event.gz','finance24:bot/archive/event.gz'])
    def test_existing_archive_no_mkdir(self):
        self.dst.parent.mkdir()
        self.move();self.assertEqual(self.client.calls,['ls','mv']);self.assertEqual(self.dst.read_bytes(),b'financial data');self.assertFalse(self.src.exists())
    def test_missing_archive_created_once(self):
        self.move();self.assertEqual(self.client.calls,['ls','mkdir','ls','mv']);self.assertTrue(self.dst.exists())
    def race(self,code=54,reason=b'MEGACMD operation failed',kind='dir'):
        orig=self.client._exec
        def exec_(name,args,timeout):
            if name=='mkdir':
                self.client.calls.append(name)
                if kind=='dir':self.dst.parent.mkdir()
                if kind=='file':self.dst.parent.write_bytes(b'x')
                raise subprocess.CalledProcessError(code,['mega-mkdir'],stderr=reason)
            return orig(name,args,timeout)
        return patch.object(self.client,'_exec',side_effect=exec_)
    def test_54_with_verified_directory(self):
        with self.race():self.move()
        self.assertEqual(self.client.calls,['ls','mkdir','ls','ls','mv']);self.assertTrue(self.dst.exists())
    def test_54_without_directory_fails(self):
        with self.race(kind='none'),self.assertRaises(subprocess.CalledProcessError):self.move()
        self.assertTrue(self.src.exists());self.assertNotIn('mv',self.client.calls)
    def test_54_file_not_directory(self):
        with self.race(kind='file'),self.assertRaises(subprocess.CalledProcessError):self.move()
        self.assertTrue(self.src.exists());self.assertNotIn('mv',self.client.calls)
    def test_permission_not_suppressed(self):
        with self.race(reason=b'authentication failed or access denied'),self.assertRaises(subprocess.CalledProcessError):self.move()
        self.assertTrue(self.src.exists());self.assertNotIn('mv',self.client.calls)
    def test_network_not_suppressed(self):
        with self.race(reason=b'network timeout'),self.assertRaises(subprocess.CalledProcessError):self.move()
        self.assertTrue(self.src.exists());self.assertNotIn('mv',self.client.calls)
    def test_existing_destination_never_overwritten(self):
        self.dst.parent.mkdir();self.dst.write_bytes(b'original')
        with self.assertRaises(subprocess.CalledProcessError):self.move()
        self.assertTrue(self.src.exists());self.assertEqual(self.dst.read_bytes(),b'original');self.assertNotIn('mv',self.client.calls)
    def test_positive_53_from_vendor(self):
        with patch('mega_cmd.subprocess.run',return_value=subprocess.CompletedProcess([],53,b'',b'')):
            with self.assertRaises(subprocess.CalledProcessError) as ctx:MegaCMD._exec(self.client,'ls',['/missing/'],5)
        self.assertEqual(ctx.exception.stderr,b'remote not found')
    def test_unknown_listing_error_not_create(self):
        with patch.object(self.client,'_exec',side_effect=subprocess.CalledProcessError(1,['mega-ls'],stderr=b'MEGACMD operation failed')) as f:
            with self.assertRaises(subprocess.CalledProcessError):self.move()
            self.assertEqual(f.call_count,1)
