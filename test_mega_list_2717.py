import subprocess, tempfile, unittest
from pathlib import Path
from unittest.mock import patch
from mega_cmd import MegaCMD
from mega_backup import _rclone_failure_category

HEADER=b'FLAGS VERS SIZE DATE HANDLE NAME\n'
FILE1=b'---- >999 3 2026-11-25T00:00:00 H:AAAAAAAA file.gz\n'
FILE2=b'---- 1 3 2026-11-25T00:00:01 H:BBBBBBBB file.gz\n'
DIR1=b'd--- - - 2026-11-25T00:00:00 H:CCCCCCCC folder\n'
DIR2=b'd--- - - 2026-11-25T00:00:00 H:DDDDDDDD folder\n'

class ListingTests(unittest.TestCase):
    def setUp(self):
        self.m=MegaCMD({},'x','y');self.addCleanup(self.m.close)
        self.m._ready=True
    def test_vendor_version_count_over_999(self):
        items=MegaCMD.parse_listing(HEADER+FILE1+DIR1,handles=True)
        self.assertEqual(items[0]['Size'],3);self.assertEqual(items[0]['Name'],'file.gz');self.assertTrue(items[1]['IsDir'])
    def test_exact_file_duplicates(self):
        calls=[]
        def exec_(name,args,timeout):
            calls.append((name,args))
            if name=='ls':return HEADER+FILE1+FILE2+DIR1
            self.assertEqual(name,'get');self.assertIn(args[0],('H:AAAAAAAA','H:BBBBBBBB'))
            (Path(args[1])/'file.gz').write_bytes(b'abc');return b''
        with patch.object(self.m,'_exec',side_effect=exec_):
            result=self.m.run(['rclone','lsf','--files-only','finance24:bot/archive'],text=True)
        self.assertEqual(result.stdout,'file.gz\n');self.assertEqual(len(calls),3)
        self.assertIn('--show-handles',calls[0][1])
    def test_equal_size_different_content_is_conflict(self):
        def exec_(name,args,timeout):
            if name=='ls':return HEADER+FILE1+FILE2
            (Path(args[1])/'file.gz').write_bytes(b'abc' if args[0]=='H:AAAAAAAA' else b'xyz');return b''
        with patch.object(self.m,'_exec',side_effect=exec_):
            with self.assertRaises(subprocess.CalledProcessError) as ctx:self.m._list('/bot/archive',False,5)
        self.assertEqual(_rclone_failure_category(ctx.exception),'MEGACMD_DUPLICATE_CONTENT_CONFLICT')
    def test_duplicate_folders_are_not_merged(self):
        with patch.object(self.m,'_exec',return_value=HEADER+DIR1+DIR2) as fn:
            with self.assertRaises(subprocess.CalledProcessError) as ctx:self.m._list('/bot/archive',False,5)
        self.assertEqual(_rclone_failure_category(ctx.exception),'MEGACMD_DUPLICATE_NODES');self.assertEqual(fn.call_count,1)
    def test_irrelevant_file_duplicates_do_not_block_directory_list(self):
        with patch.object(self.m,'_exec',return_value=HEADER+FILE1+FILE2+DIR1) as fn:
            result=self.m.run(['rclone','lsf','--dirs-only','finance24:bot/archive'],text=True)
        self.assertEqual(result.stdout,'folder/\n');self.assertEqual(fn.call_count,1)
    def test_unverified_duplicate_is_not_empty(self):
        with patch.object(self.m,'_exec',return_value=HEADER+FILE1+FILE2):
            with self.assertRaises(subprocess.CalledProcessError) as ctx:self.m._list('/bot/archive',False,5)
        self.assertEqual(_rclone_failure_category(ctx.exception),'MEGACMD_DUPLICATE_UNVERIFIED')
    def test_disappearing_duplicate_not_classified_as_missing_folder(self):
        def exec_(name,args,timeout):
            if name=='ls':return HEADER+FILE1+FILE2
            raise subprocess.CalledProcessError(53,['mega-get'],stderr=b'remote not found')
        with patch.object(self.m,'_exec',side_effect=exec_):
            with self.assertRaises(subprocess.CalledProcessError) as ctx:self.m._list('/bot/archive',False,5)
        self.assertEqual(_rclone_failure_category(ctx.exception),'MEGACMD_DUPLICATE_UNVERIFIED')
    def test_empty_folder_and_bad_format(self):
        with patch.object(self.m,'_exec',return_value=HEADER):self.assertEqual(self.m._list('/empty',False,5),[])
        with patch.object(self.m,'_exec',return_value=b'unexpected output\n'):
            with self.assertRaises(subprocess.CalledProcessError) as ctx:self.m._list('/bot/archive',False,5)
        self.assertEqual(_rclone_failure_category(ctx.exception),'MEGACMD_LIST_FORMAT')
    def test_file_folder_name_collision(self):
        with patch.object(self.m,'_exec',return_value=HEADER+FILE1+DIR1.replace(b'folder',b'file.gz')):
            with self.assertRaises(subprocess.CalledProcessError) as ctx:self.m._list('/bot/archive',False,5,'files')
        self.assertEqual(_rclone_failure_category(ctx.exception),'MEGACMD_DUPLICATE_NODES')

if __name__=='__main__':unittest.main()
