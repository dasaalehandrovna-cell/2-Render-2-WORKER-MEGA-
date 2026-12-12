import json
import os
from pathlib import Path
import tempfile
import unittest
from mega_rc import RcloneRC, local_preflight

class RCListContractTests(unittest.TestCase):
    def test_raw_prefix_recursive_and_metadata(self):
        entry={'Path':'root/snap/chat_123/finance.sqlite3.gz','Size':42,'IsDir':False,'ID':'abc'}
        self.assertEqual(RcloneRC._relative_listing({'list':[entry]},'root/snap',recurse=True),[dict(entry,Path='chat_123/finance.sqlite3.gz')])
        self.assertEqual(entry['Path'],'root/snap/chat_123/finance.sqlite3.gz')
    def test_root_and_empty(self):
        self.assertEqual(RcloneRC._relative_listing({'list':[]},'root',recurse=False),[])
        entry={'Path':'file','IsDir':False}
        self.assertEqual(RcloneRC._relative_listing({'list':[entry]},'',recurse=False),[entry])
    def test_malformed_and_wrong_prefix_fail_closed(self):
        for path in ('rootish/file','file','root/../file','root/','root//file','root/a/file'):
            with self.subTest(path=path),self.assertRaises(ValueError):
                RcloneRC._relative_listing({'list':[{'Path':path}]},'root',recurse=False)
    def test_realistic_emulator_preflight(self):
        local_preflight(str(Path(__file__).with_name('fake_rcd_2711.py')))
    def test_mega_listing_relative(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)/'fake_cloud'/'backups'/'snap';(root/'chat_123').mkdir(parents=True)
            (root/'chat_123'/'finance.sqlite3.gz').write_bytes(b'data');(root/'manifest.json').write_text('{}')
            rc=RcloneRC(str(Path(__file__).with_name('fake_rcd_2711.py')),dict(os.environ,HOME=tmp))
            try:
                location='finance24:backups/snap'
                raw=rc.call('operations/list',{'fs':'finance24:','remote':'backups/snap','opt':{'filesOnly':True}},5)
                self.assertEqual([x['Path'] for x in raw['list']],['backups/snap/manifest.json'])
                self.assertEqual(rc.run(['rclone','lsf','--dirs-only','--max-depth','1',location],timeout=5,text=True).stdout,'chat_123/\n')
                entries=json.loads(rc.run(['rclone','lsjson','--recursive',location],timeout=5,text=True).stdout)
                self.assertEqual(sorted(x['Path'] for x in entries),['chat_123','chat_123/finance.sqlite3.gz','manifest.json'])
                self.assertEqual(rc.starts,1)
            finally:rc.close()
