import tempfile,unittest,sqlite3,json,gzip
from pathlib import Path
from contextlib import closing
from unittest.mock import patch
import bot,ui
from storage import Storage
from finance_parser import Transaction
from critical_recovery import replay_one,seq_checkpoint

class OperationDisplay(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup);self.root=Path(tmp.name)
        self.s=Storage(self.root/'db');self.cid=12345;self.day='2026-11-28'
        self.s.add_transaction(self.cid,'initial','2026-11-27',Transaction(100000,'ARS','start',False),99)
        for i in range(15):self.s.add_transaction(self.cid,str(i),self.day,Transaction(-100,'ARS',f'item_{i:02}',False),i+1)
        self.s.update_panel(self.cid,view_date=self.day,currency='ARS')
    def labels(self,markup):return [b['text'] for row in markup['keyboard'] for b in row]
    def test_days_and_preferences(self):
        with patch.object(bot,'STORE',self.s),patch.object(bot,'render'),patch.object(bot,'can_manage',return_value=True):
            self.s.update_panel(self.cid,view_screen='running',running_page=2)
            for label,want in [('◀️ День','2026-11-27'),('День ▶️',self.day)]:
                self.assertTrue(bot.handle_menu(self.cid,self.cid,label));p=self.s.panel(self.cid)
                self.assertEqual((p['view_screen'],p['view_date'],p['running_page']),('running',want,0))
            bot.handle_menu(self.cid,self.cid,ui.OP_STYLE_HOME)
            for choices,name in [(ui.OP_WINDOW_CHOICES,'operations_one_window'),(ui.OP_BALANCE_CHOICES,'running_inline_balance')]:
                label=next(iter(choices));self.assertTrue(bot._routing_control(label));bot.handle_menu(self.cid,self.cid,label);bot.handle_menu(self.cid,self.cid,label)
                self.assertEqual(self.s.panel(self.cid)[name],1)
                bot.handle_menu(self.cid,self.cid,list(choices)[1]);self.assertEqual(self.s.panel(self.cid)[name],0)
        self.assertIn('◀️ День',self.labels(ui.running_view(self.s,self.cid,self.day,'ARS')[1]))
    def test_expanded_and_compact_balances(self):
        text,kb=ui.operations_view(self.s,self.cid,self.day,'ARS');self.assertIn('Список записей ▶️',self.labels(kb));self.assertEqual(text.count('item_'),7)
        self.s.set_operation_display(self.cid,'operations_one_window',1)
        text,kb=ui.operations_view(self.s,self.cid,self.day,'ARS');self.assertEqual(text.count('item_'),15);self.assertNotIn('Список записей ▶️',self.labels(kb))
        text,kb=ui.running_view(self.s,self.cid,self.day,'ARS');self.assertEqual(text.count('↳ Остаток:'),15)
        self.s.set_operation_display(self.cid,'running_inline_balance',1)
        for asc in (0,1):
            self.s.update_panel(self.cid,operation_ascending=asc)
            text,kb=ui.running_view(self.s,self.cid,self.day,'ARS');self.assertNotIn('item_',text);self.assertNotIn('↳ Остаток:',text)
            self.assertIn('#1 −1 (<b>999</b>)'.replace('#1 ','#2 '),text);self.assertIn('#16 −1 (<b>985</b>)',text)
            self.assertEqual(text.count('(<b>'),15)
        self.assertEqual(self.s.summary(self.cid,self.day,'ARS')['closing'],98500)
    def test_edit_uses_same_extended_page(self):
        self.s.set_operation_display(self.cid,'operations_one_window',1);self.s.update_panel(self.cid,view_screen='operations')
        rows,_=self.s.entries(self.cid,self.day,'ARS',limit=40)
        rec,caption,_=ui.operation_caption_rows(rows)[-1]
        with patch.object(bot,'STORE',self.s),patch.object(bot,'render'),patch.object(bot,'can_manage',return_value=True),patch.object(bot,'_send_edit_template') as send:
            self.assertTrue(bot.handle_menu(self.cid,self.cid,caption));self.assertEqual(send.call_args.args[1]['uid'],rec['uid'])
        self.assertTrue(bot._routing_control('Список записей ▶️'))
    def test_preferences_critical_replay(self):
        base=self.root/'base.sqlite3'
        with closing(self.s.connect(self.cid,'ui')) as src,closing(sqlite3.connect(base)) as dst:src.backup(dst)
        with closing(sqlite3.connect(base)) as db:cursor=seq_checkpoint(db)
        for name in ('operations_one_window','running_inline_balance'):self.s.set_operation_display(self.cid,name,1)
        with closing(self.s.connect(self.cid,'ui')) as db:
            events=[{'seq':i,'table':t,'action':a,'key':json.loads(k),'row':json.loads(r),'utc':u} for i,t,a,k,r,u in db.execute('SELECT id,table_name,action,key_json,row_json,recorded_at FROM critical_events WHERE id>? ORDER BY id',(cursor,))]
        self.assertEqual(len(events),2);tail=self.root/'tail.gz'
        with gzip.open(tail,'wt') as f:json.dump({'kind':'pereprava_critical_rows_v1','chat_id':self.cid,'module':'ui','events':events},f)
        self.assertEqual(replay_one(base,'ui',[tail]),2)
        with closing(sqlite3.connect(base)) as db:self.assertEqual(dict(db.execute("SELECT name,value FROM ui_preferences WHERE name IN ('operations_one_window','running_inline_balance')")),{'operations_one_window':1,'running_inline_balance':1})

if __name__=='__main__':unittest.main()
