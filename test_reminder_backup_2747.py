import json,os,shutil,sqlite3,tempfile,time,unittest,urllib.error,urllib.request
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from mega_backup import MegaSnapshots
from reminder_backup import operate
import test_reminder_2744 as integration
from test_reminder_2744 import CID,KEY
import bot,reminder_bridge as rem

class CloudJournal(unittest.TestCase):
    def test_rcd_transport(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);(root/'fake_cloud'/'scope').mkdir(parents=True)
            mega=MegaSnapshots(root/'db',environ={'MEGA_ENABLED':'1','MEGA_BACKUP_DIR_mini':'scope','MEGA_EMAIL':'x','MEGA_PASSWORD':'x','RCLONE_BIN':str(Path(__file__).with_name('fake_rcd_2711.py')),'HOME':tmp,'PATH':os.environ['PATH']})
            self.assertTrue(mega._setup());self.addCleanup(mega._rc.close)
            cid=123;key='b'*24
            e={'role':'reminders','chat_id':cid,'entity':'reminders','row_id':key,'revision':1,'event_id':f'reminders:{cid}:reminders:{key}:1','payload':json.dumps({'id':key,'revision':1,'text':'test'})}
            self.assertEqual(operate(mega,CID,{'action':'list'})['chats'],[])
            self.assertEqual(operate(mega,CID,{'action':'events','chat_id':cid,'events':[e]})['accepted'],[e['event_id']])
            self.assertEqual(operate(mega,CID,{'action':'list'})['chats'],[cid])
            self.assertEqual(len(operate(mega,CID,{'action':'restore','chat_id':cid})['events']),1)
            restored=operate(mega,CID,{'action':'restore','chat_id':cid})
            operate(mega,CID,{'action':'snapshot','chat_id':cid,'events':restored['events'],'covered':restored['covered']})
            arc=root/'fake_cloud'/'scope'/'reminders_archive_v1'/str(CID)/str(cid)
            self.assertEqual(len(list(arc.glob('*.json'))),1)
            self.assertEqual(len(operate(mega,CID,{'action':'restore','chat_id':cid})['events']),1)

    def test_immutable_revision_restore_and_checksum(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);(root/'cloud'/'scope').mkdir(parents=True)
            mega=MegaSnapshots(root/'db',environ={'MEGA_ENABLED':'1','MEGA_BACKUP_DIR_mini':'scope','MEGA_EMAIL':'x','MEGA_PASSWORD':'x','RCLONE_BIN':str(Path(__file__).with_name('fake_rclone_275.py'))})
            mega._rclone_env=dict(os.environ,FAKE_MEGA_ROOT=str(root/'cloud'))
            cid=-123;key='a'*24
            def e(v,text):return {'role':'reminders','chat_id':cid,'entity':'reminders','row_id':key,'revision':v,'event_id':f'reminders:{cid}:reminders:{key}:{v}','payload':json.dumps({'id':key,'revision':v,'text':text})}
            def put(event):return operate(mega,CID,{'action':'events','chat_id':cid,'events':[event]})
            self.assertEqual(operate(mega,CID,{'action':'list'}),{'chats':[]})
            newer=e(2,'changed');self.assertEqual(put(newer)['accepted'],[newer['event_id']]);put(e(1,'old'));put(newer)
            folder=root/'cloud'/'scope'/'reminders_v1'/str(CID)/str(cid)
            self.assertEqual(len(list(folder.iterdir())),2)
            self.assertEqual(operate(mega,CID,{'action':'list'})['chats'],[cid]);self.assertEqual(operate(mega,CID+1,{'action':'list'})['chats'],[])
            rows=operate(mega,CID,{'action':'restore','chat_id':cid})['events'];self.assertEqual(json.loads(rows[0]['payload'])['text'],'changed')
            with self.assertRaises(ValueError):put({**newer,'row_id':'../bad'})
            next(folder.iterdir()).write_text('corrupt')
            with self.assertRaises(ValueError):operate(mega,CID,{'action':'restore','chat_id':cid})

class ColdBoot(integration.Bridge):
    # The inherited roundtrip and auth tests run against the upgraded gateway too.
    def test_cold_restore_nonowner_and_group(self):
        uid=CID+1;group=-10001
        def post(body):
            req=urllib.request.Request(self.rem_url+'/v1/update',data=json.dumps(body).encode(),headers={'Authorization':'Bearer '+KEY,'Content-Type':'application/json'},method='POST')
            with urllib.request.urlopen(req,timeout=5) as res:return json.load(res)
        def msg(cid,user,text,mid):return {'update_id':mid,'message':{'chat':{'id':cid,'type':'private' if cid>0 else 'supergroup','first_name':'User'},'from':{'id':user,'is_bot':False},'text':text,'message_id':mid,'date':int(time.time())}}
        # Real authenticated dispatcher request, not a public unauthenticated endpoint.
        post(msg(uid,uid,'/remind Other user',21));post(msg(group,uid,'/remind Group reminder',22))
        cloud=self.cloud/'rem-test'/'reminders_v1'/str(CID)
        for _ in range(450):
            if all((cloud/str(c)).exists() and list((cloud/str(c)).glob('*.json')) for c in (uid,group)):break
            time.sleep(.05)
        else:self.fail('MEGA backup was not written')
        self.proc.terminate();self.proc.wait(3);shutil.rmtree(self.root/'reminders')
        self.start_remote()
        for cid,text in [(uid,'Other user'),(group,'Group reminder')]:
            with closing(sqlite3.connect(self.root/'reminders'/f'chat_{cid}.sqlite3')) as db:
                self.assertEqual(db.execute('SELECT text FROM reminders').fetchone()[0],text)
                self.assertEqual(db.execute('SELECT chat_id FROM targets').fetchone()[0],cid)
        req=urllib.request.Request(self.main_url+'/v1/reminder-backup',data=b'{"action":"list"}',headers={'Authorization':'Bearer wrong','X-Module':'reminders'},method='POST')
        with self.assertRaises(urllib.error.HTTPError) as err:urllib.request.urlopen(req,timeout=2)
        self.assertEqual(err.exception.code,403)
        with patch.object(bot,'can_manage',return_value=False),patch.object(rem,'callback') as cb:
            bot.handle_callback({'id':'no','data':'rem:add','from':{'id':uid},'message':{'chat':{'id':group,'type':'supergroup'},'message_id':1}});cb.assert_not_called()

if __name__=='__main__':unittest.main()
