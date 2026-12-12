import hashlib,json,tempfile,unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import reminder_backup as rb

class Recovery(unittest.TestCase):
    def setUp(self):
        self.mega=SimpleNamespace(enabled=True,remote_dir='test',_rclone_env={})
        self.files={};self.listing=[]
    def add(self,rev,text,route=None):
        k='a'*24; row={'id':k,'revision':rev,'text':text}
        if route is not None:row['delivery_route']=route
        e={'role':'reminders','chat_id':1,'entity':'reminders','row_id':k,'revision':rev,'event_id':f'reminders:1:reminders:{k}:{rev}','payload':json.dumps(row)}
        raw=rb.encode([e]);name=hashlib.sha256(raw).hexdigest()+'.json';self.files[name]=raw
        item={'Path':name,'Size':len(raw),'IsDir':False};self.listing.append(item);return item
    def restore(self):
        def run(mega,args,**kwargs):
            if args[0]=='lsjson':return json.dumps(self.listing)
            if args[0]=='copyto':
                Path(args[-1]).write_bytes(self.files[args[1].split('/')[-1]]);return ''
            raise AssertionError(args)
        with patch.object(rb,'_run',side_effect=run):return rb.operate(self.mega,1,{'action':'restore','chat_id':1})['events']
    def test_duplicate_verified(self):
        item=self.add(1,'old');self.listing.append(dict(item));self.add(2,'new')
        self.assertEqual(json.loads(self.restore()[0]['payload'])['text'],'new')
    def test_duplicate_different_size(self):
        item=self.add(1,'old');self.listing.append(dict(item,Size=item['Size']+1))
        with self.assertRaisesRegex(ValueError,'duplicate journal object'):self.restore()
    def test_corrupt_duplicate_still_rejected(self):
        item=self.add(1,'old');self.listing.append(dict(item));self.files[item['Path']]=b'x'*item['Size']
        with self.assertRaisesRegex(ValueError,'journal checksum'):self.restore()
    def test_auto_equivalence(self):
        self.add(1,'old');self.add(1,'old','auto');self.assertEqual(len(self.restore()),1)
    def test_conflicting_latest(self):
        self.add(2,'a');self.add(2,'b');self.add(1,'old')
        with self.assertRaisesRegex(ValueError,'conflicting revision'):self.restore()
    def test_superseded_conflict(self):
        self.add(1,'a');self.add(1,'b');self.add(2,'new');self.assertEqual(self.restore()[0]['revision'],2)
    def test_safe_reason(self):
        self.assertEqual(rb.error_code(ValueError('journal checksum')),'JOURNAL_CHECKSUM_INVALID')
        self.assertEqual(rb.error_code(ValueError('secret')),'INVALID_REQUEST')
if __name__=='__main__':unittest.main()
