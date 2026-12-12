import tempfile,unittest,gzip
from pathlib import Path
from unittest.mock import Mock,patch
from storage import Storage
from forwarding_sql import ForwardEngine,ForwardStore
from finance_parser import Transaction
from panel_ui import PanelUI
from render_memory import Cache,SpillIndex
import bot

D='2026-12-06';SRC=-1001;DST=2002;DST2=-1003;MID=42

def tx(n,note='test',currency='ARS'):return Transaction(n,currency,note,False)

class LinkSync(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory();self.addCleanup(t.cleanup)
        self.s=Storage(t.name);self.r=ForwardStore(t.name,DST);self.tg=Mock()
        self.changed=Mock();self.e=ForwardEngine(self.r,self.s,self.tg,panel_changed=self.changed)
        self.base=f'tg:{SRC}:{MID}'
        for d,dm in [(DST,100),(DST2,101)]:
            self.r.claim(SRC,MID,d,True,'',D);self.r.record_copy(SRC,MID,d,dm)
    def copy(self,d):return f'fwd:{SRC}:{MID}:{d}'
    def seed(self,amount=0):
        self.s.add_transaction(SRC,self.base,D,tx(amount),MID)
        for d,dm in [(DST,100),(DST2,101)]:
            self.s.add_transaction(d,self.copy(d),D,tx(amount),dm,origin_chat_id=SRC,origin_uid=self.e._fallback_uid(SRC,MID,1))
    def sync(self):self.e.propagate_finance_change(SRC,MID,source_backed=True)
    def test_fallback_uid_repair_zero_to_negative_and_positive(self):
        self.seed();source=self.s.transaction_by_key(SRC,self.base)
        ids=[self.s.transaction_by_key(d,self.copy(d))['uid'] for d in (DST,DST2)]
        self.s.edit_transaction_by_uid(SRC,source['uid'],tx(-700,'new'))
        self.sync()
        for d,uid in zip((DST,DST2),ids):
            r=self.s.transaction_by_key(d,self.copy(d));self.assertEqual((r['uid'],r['origin_uid'],r['amount_minor'],r['note']),(uid,source['uid'],-700,'new'));self.assertTrue(self.s.verify_finance(d)['ok'])
        self.s.edit_transaction_by_uid(SRC,source['uid'],tx(800,'incoming'));self.sync()
        self.assertEqual(self.s.transaction_by_key(DST,self.copy(DST))['amount_minor'],800)
        self.assertEqual(self.tg.call.call_count,4)
    def test_sparse_parts_dates_local_edit_and_local_delete(self):
        self.s.add_transactions(SRC,self.base,D,[tx(-100),tx(-200,'usd','USD'),tx(-300)],MID)
        parts=self.e.source_parts(self.s.message_transactions(SRC,self.base))
        for d,dm in [(DST,100),(DST2,101)]:self.s.sync_linked_parts(d,self.copy(d),SRC,parts,dm)
        p2=self.s.transaction_by_key(SRC,self.base+':p2');d2=self.s.transaction_by_key(DST,self.copy(DST)+':p2');d3=self.s.transaction_by_key(DST,self.copy(DST)+':p3')
        self.s.edit_transaction_by_uid(DST,d2['uid'],tx(-999,'local','USD'))
        self.s.delete_transaction_by_uid(DST,d3['uid'])
        self.s.delete_transaction_by_key(SRC,self.base)
        self.s.edit_transaction_by_uid(SRC,p2['uid'],tx(400,'source','USD'),day='2026-12-07')
        self.sync();self.assertIsNone(self.s.transaction_by_key(DST,self.copy(DST)))
        r=self.s.transaction_by_key(DST,self.copy(DST)+':p2');self.assertEqual((r['uid'],r['origin_uid'],r['amount_minor'],r['day_key']),(d2['uid'],p2['uid'],400,'2026-12-07'))
        self.assertIsNone(self.s.transaction_by_key(DST,self.copy(DST)+':p3'));self.assertTrue(self.s.verify_finance(DST)['ok']);self.assertTrue(self.s.verify_finance(DST2)['ok'])
    def test_button_edits_source_and_same_owner_copy(self):
        self.seed(-100)
        with patch.object(bot,'STORE',self.s),patch.object(bot,'chat_owner',return_value=DST),patch.object(bot,'chat_engine',return_value=self.e),patch.object(bot,'MEGA'),patch.object(bot,'_schedule_link_change',side_effect=lambda src,mid,*a,**kw:self.e.propagate_finance_change(src,mid,source_backed=True)):
            r=self.s.transaction_by_key(SRC,self.base);self.assertTrue(bot._finance_change(SRC,r,tx(-300,'from source'),expected_revision=r['revision']))
            r=self.s.transaction_by_key(DST,self.copy(DST));self.assertEqual(r['amount_minor'],-300);self.assertTrue(bot._finance_change(DST,r,tx(500,'from copy'),expected_revision=r['revision']))
        for d,base in [(SRC,self.base),(DST,self.copy(DST)),(DST2,self.copy(DST2))]:self.assertEqual(self.s.transaction_by_key(d,base)['amount_minor'],500)
    def test_other_delivery_cannot_be_stolen(self):
        self.seed(-100);source=self.s.transaction_by_key(SRC,self.base)
        self.s.add_transaction(DST,'unrelated',D,tx(-1),999,origin_chat_id=SRC,origin_uid=source['uid'])
        before=self.s.transaction_by_key(DST,self.copy(DST))
        with self.assertRaisesRegex(ValueError,'another delivery'):self.s.sync_linked_parts(DST,self.copy(DST),SRC,self.e.source_parts([source]),100)
        self.assertEqual(self.s.transaction_by_key(DST,self.copy(DST)),before)
    def test_no_new_copy_on_same_edit(self):
        self.seed(-100);self.sync();r=self.s.transaction_by_key(DST,self.copy(DST));self.sync();self.assertEqual(self.s.transaction_by_key(DST,self.copy(DST))['revision'],r['revision']);self.assertEqual(len(self.s.message_transactions(DST,self.copy(DST))),1)

class Memory(unittest.TestCase):
    def test_cache_lru(self):
        c=Cache(2);c['a']=1;c['b']=2;self.assertEqual(c.get('a'),1);c['c']=3;self.assertNotIn('b',c);self.assertEqual(len(c),2)
    def test_spilled_index(self):
        i=SpillIndex(2);i['a']=(1,b'abc');i['b']=(2,'str');i['c']=(3,'three');self.assertIsNotNone(i.db);self.assertFalse(i.memory);self.assertEqual(i['a'],(1,b'abc'));i['a']=(4,b'def');self.assertEqual(dict(i)['a'],(4,b'def'));del i['b'];self.assertEqual(set(i),{'a','c'});i.release_memory()
    def test_panel_idle_eviction_no_generation_reuse(self):
        panel=PanelUI();s=object();g=panel.begin(s,1);old=panel.states[s,1];old.touched-=1900;panel.prune(old.touched+1965);self.assertNotIn((s,1),panel.states);self.assertNotEqual(panel.begin(s,1),g);self.assertFalse(panel.current(s,1,g))
    def test_csv_stream_to_path(self):
        with tempfile.TemporaryDirectory() as t:
            s=Storage(t);s.add_transaction(1,'one',D,tx(100),1)
            def capture(cid,name,path,**kw):
                self.assertTrue(path.is_file());self.assertIn('one',gzip.open(path,'rt').read())
            with patch.object(bot,'STORE',s),patch.object(bot,'TG') as telegram:
                telegram.send_document_from_path.side_effect=capture;bot.export_csv(1);telegram.send_document.assert_not_called()

if __name__=='__main__':unittest.main()
