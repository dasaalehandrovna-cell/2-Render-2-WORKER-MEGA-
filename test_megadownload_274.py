"""2.7.4 MEGA navigation cache, independent download, Telegram streaming."""
import io
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
import subprocess
import bot
from mega_backup import MegaSnapshots, MegaUploadError


class MegaDownload274Tests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.mega=MegaSnapshots(self.root, environ={
            'MEGA_ENABLED':'1','MEGA_BACKUP_DIR_mini':'/render/only',
            'MEGA_BROWSER_CACHE_SECONDS':'900'})
        self.mega._rclone_env={}
        self.item={'path':'finance_2_6/20261124T020559Z_aaa0004c/chat_8592220081/forwarding.sqlite3.gz',
                   'name':'forwarding.sqlite3.gz','size':0,'is_dir':False}

    def test_folder_revisit_uses_cache_and_force_refresh_fetches_again(self):
        result=[{'Path':'finance_2_6','IsDir':True,'Size':0,'ModTime':'2026-11-23T00:00:00Z'}]
        calls=[]
        def fake_run(args,**kwargs):
            calls.append(args)
            return subprocess.CompletedProcess(args,0,stdout=json.dumps(result),stderr='')
        with patch('mega_backup.subprocess.run',side_effect=fake_run):
            self.assertEqual(len(self.mega.list_remote_files()),1)
            self.assertEqual(len(self.mega.list_remote_files()),1)
            self.assertEqual(len(calls),1)
            self.assertEqual(self.mega.browser_cache_hits,1)
            self.mega.list_remote_files(force=True)
            self.assertEqual(len(calls),2)

    def test_cat_succeeds_without_network_mutex_or_copyto(self):
        calls=[]
        def fake_run(args,**kwargs):
            calls.append(args)
            self.assertIn('cat',args)
            kwargs['stdout'].write(b'GZIP_BYTES')
            return subprocess.CompletedProcess(args,0,stderr=b'')
        self.assertFalse(hasattr(self.mega,'_snapshot_remote_lock'))
        self.assertFalse(hasattr(self.mega,'_critical_remote_lock'))
        with patch('mega_backup.subprocess.run',side_effect=fake_run):
            dest=self.root/'download'
            self.assertEqual(self.mega.download_remote_file(self.item,dest),dest)
            self.assertEqual(dest.read_bytes(),b'GZIP_BYTES')
        self.assertEqual(len(calls),1)
        self.assertIn('render/only',calls[0][-1])

    def test_cat_fallback_copyto(self):
        calls=[]
        def fake_run(args,**kwargs):
            calls.append(args)
            if 'cat' in args:
                raise subprocess.CalledProcessError(1,args,stderr=b'cannot read remote')
            if 'copyto' in args:
                Path(args[-1]).write_bytes(b'GZIP_FALLBACK')
                return subprocess.CompletedProcess(args,0,stderr=b'')
            raise AssertionError(args)
        with patch('mega_backup.subprocess.run',side_effect=fake_run):
            dest=self.root/'download'
            self.assertEqual(self.mega.download_remote_file(self.item,dest),dest)
            self.assertEqual(dest.read_bytes(),b'GZIP_FALLBACK')
        self.assertEqual(len(calls),2)

    def test_error_stage_and_selection_is_immutable(self):
        self.mega.browser_files=[dict(self.item)]
        self.mega.browser_at=time.time()
        selected=self.mega.select_browser_file(0)
        self.mega.browser_files.clear()  # background refresh can clear it
        self.assertEqual(selected,self.item)
        with patch('mega_backup.subprocess.run',side_effect=subprocess.CalledProcessError(
                1,['rclone'],stderr=b'429 too many requests')):
            with self.assertRaisesRegex(MegaUploadError,'MEGA_DOWNLOAD_RATE_LIMIT_OR_QUOTA'):
                self.mega.download_remote_file(selected,self.root/'download')
        with self.assertRaises(MegaUploadError):
            self.mega.download_remote_file({**selected,'path':'../../etc/passwd.db'},self.root/'download')
        with self.assertRaises(MegaUploadError):
            self.mega.download_remote_file({**selected,'size':41*1024*1024},self.root/'download')

    def test_telegram_multipart_streams_file_from_disk(self):
        raw=b'GZIP_ARCHIVE_CONTENT'
        path=self.root/'download.gz'
        path.write_bytes(raw)
        instances=[]
        class FakeResponse:
            status=200
            def read(self,n=-1):
                return b'{"ok":true,"result":{"message_id":888}}'
        class FakeConn:
            def __init__(self,host,timeout):
                self.host,self.timeout=host,timeout
                self.headers={}
                self.data=io.BytesIO()
                instances.append(self)
            def putrequest(self,method,path):
                self.method,self.path=method,path
            def putheader(self,key,value):self.headers[key]=value
            def endheaders(self):pass
            def send(self,payload):self.data.write(payload)
            def getresponse(self):return FakeResponse()
            def close(self):pass
        with patch('bot.http.client.HTTPSConnection',FakeConn):
            result=bot.Telegram('fake-token').send_document_from_path(
                1234,'forwarding.sqlite3.gz',path)
        self.assertEqual(result['message_id'],888)
        self.assertEqual(instances[0].headers['Content-Length'],str(len(instances[0].data.getvalue())))
        self.assertIn(raw,instances[0].data.getvalue())
        self.assertIn(b'filename="forwarding.sqlite3.gz"',instances[0].data.getvalue())

    def test_manual_list_refresh_button_not_snapshot(self):
        import ui
        text,markup=ui.mega_settings_view({'active':True,'pending':0,'remote_dir':'a'},
                                            listing=[self.item],folder='some/dir')
        self.assertTrue(any('🔃 Список MEGA'==b['text'] for row in markup['keyboard'] for b in row))
        self.assertTrue(any('🔄 Обновить MEGA'==b['text'] for row in markup['keyboard'] for b in row))

if __name__=='__main__':unittest.main()
