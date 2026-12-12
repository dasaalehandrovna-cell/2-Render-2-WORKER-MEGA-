import hashlib,json,tempfile,unittest,shutil,subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import reminder_backup as rb

class Compact(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory();self.addCleanup(t.cleanup);self.root=Path(t.name);(self.root/'scope').mkdir()
        self.mega=SimpleNamespace(enabled=True,remote_dir='scope',_rclone_env={},rclone='fake',restore_cache=None)
        self.mega._upload=lambda cmd:shutil.copyfile(cmd[-2],self.target(cmd[-1],True))
        self.calls=[];self.fail_download=False;self.fail_delete=False
        p=patch.object(rb,'_run',side_effect=self.run_cloud);p.start();self.addCleanup(p.stop)
        p=patch.object(rb,'_lsf',side_effect=lambda m,p,directories=False:[x.name for x in self.target(p).iterdir() if x.is_dir()==directories] if self.target(p).is_dir() else []);p.start();self.addCleanup(p.stop)
        self.addCleanup(lambda:self.mega.restore_cache and self.mega.restore_cache.cleanup())
        self.path=self.root/'scope/reminders_v1/1/2'
    def target(self,p,parents=False):
        f=self.root/p.removeprefix('finance24:') if p.startswith('finance24:') else Path(p)
        if parents:f.parent.mkdir(parents=True,exist_ok=True)
        return f
    def run_cloud(self,m,args,**kwargs):
        op=args[0];self.calls.append(op)
        if op=='mkdir':self.target(args[-1]).mkdir(parents=True,exist_ok=True);return ''
        if op=='lsf':
            if not self.target(args[-1]).is_dir() and not kwargs.get('missing_ok'):raise FileNotFoundError(args[-1])
            return ''
        if op=='lsjson':
            d=self.target(args[-1]);return json.dumps([dict(Path=f.name,Size=f.stat().st_size,IsDir=f.is_dir()) for f in d.iterdir()] if d.exists() else [])
        if op=='copyto':
            if self.fail_download:raise subprocess.TimeoutExpired(args,120)
            shutil.copyfile(self.target(args[1]),self.target(args[2],True));return ''
        if op=='moveto':
            if self.fail_delete:raise OSError('temporary refusal')
            shutil.move(str(self.target(args[-2])),str(self.target(args[-1],True)));return ''
        raise AssertionError(op)
    def operate(self,action,**kwargs):return rb.operate(self.mega,1,dict(action=action,chat_id=2,**kwargs))
    def event(self,table,key,rev,**data):
        row=dict(id=key,revision=rev,**data)
        return dict(role='reminders',chat_id=2,entity=table,row_id=key,revision=rev,event_id=f'reminders:2:{table}:{key}:{rev}',payload=json.dumps(row))
    def legacy(self,events):
        self.operate('events',events=events)
    def test_missing_namespace_created(self):
        self.assertEqual(self.operate('list')['chats'],[])
        self.assertTrue(self.path.parent.is_dir())
        self.assertFalse(self.path.exists())
    def test_missing_configured_parent_created(self):
        (self.root/'scope').rmdir()
        self.assertEqual(self.operate('list')['chats'],[])
        self.assertTrue(self.path.parent.is_dir())
    def test_compaction_migrate_and_bound(self):
        key='a'*24
        for i in range(1,6):self.legacy([self.event('reminders',key,i,text=str(i))])
        for i in range(1,8):self.legacy([self.event('deliveries',f'{i:024x}',1,reminder_id=key,target=2,cycle=f'{i:02}',state='superseded' if i<7 else 'sent')])
        old=self.operate('restore');self.assertEqual(len(old['events']),2);self.assertEqual(len(old['covered']),12)
        self.operate('snapshot',events=old['events'],covered=old['covered']);self.assertEqual(len(list(self.path.iterdir())),1)
        archive=self.root/'scope/reminders_archive_v1/1/2'
        self.assertEqual(len(list(archive.iterdir())),12)
        for i in range(6,12):
            current=self.operate('restore');rows=[self.event('reminders',key,i,text=str(i)) if e['entity']=='reminders' else e for e in current['events']]
            self.operate('snapshot',events=rows,covered=current['covered'])
            self.assertLessEqual(len(list(self.path.iterdir())),2)
        latest=self.operate('restore');self.assertEqual(next(e['revision'] for e in latest['events'] if e['entity']=='reminders'),11)
    def test_no_delete_on_failed_readback_and_cleanup_retry(self):
        self.legacy([self.event('reminders','a'*24,1,text='safe')]);old=self.operate('restore');self.fail_download=True
        with self.assertRaises(subprocess.TimeoutExpired):self.operate('snapshot',events=old['events'],covered=old['covered'])
        self.assertTrue((self.path/old['covered'][0]).exists());self.assertNotIn('moveto',self.calls)
        self.fail_download=False;self.fail_delete=True
        result=self.operate('snapshot',events=old['events'],covered=old['covered']);self.assertTrue(result['cleanup_pending'])
        self.fail_delete=False;self.operate('snapshot',events=old['events'],covered=result['covered']);self.assertEqual(len(list(self.path.iterdir())),1)
    def test_late_legacy_file_not_deleted(self):
        key='a'*24;self.legacy([self.event('reminders',key,1,text='first')]);old=self.operate('restore')
        self.legacy([self.event('reminders',key,2,text='late')]);self.operate('snapshot',events=old['events'],covered=old['covered'])
        self.assertEqual(self.operate('restore')['events'][0]['revision'],2)

if __name__=='__main__':unittest.main()
