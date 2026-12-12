import tempfile, unittest
from unittest.mock import patch
from storage import Storage
from finance_parser import Transaction
import bot,ui

class Release2763(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.s=Storage(self.tmp.name);self.cid=123456;self.day='2026-12-04'
        self.s.update_panel(self.cid,currency='ARS',view_date=self.day)
    def test_reserve_only_amount_and_invalid(self):
        r=self.s.reserve_add(self.cid,'ARS','Family',10000)
        with patch.object(bot,'STORE',self.s),patch.object(bot,'render'),patch.object(bot,'panel_write') as failure,patch.object(bot.MEGA,'mark_dirty'):
            self.s.set_state(self.cid,self.cid,'reserve_change',catid=r,state_currency='ARS')
            self.assertTrue(bot.consume_finance_state(self.cid,self.cid,'0',41));failure.assert_called_once()
            self.assertIsNotNone(self.s.state(self.cid,self.cid))
            self.assertTrue(bot.consume_finance_state(self.cid,self.cid,'12 345',42))
            self.assertIsNone(self.s.state(self.cid,self.cid));self.assertTrue(self.s.is_control_input(self.cid,42))
            self.assertEqual(self.s.reserve_one(self.cid,'ARS',r)['label'],'Family')
            self.assertEqual(self.s.reserve_one(self.cid,'ARS',r)['amount_minor'],1234500)
            self.assertEqual(self.s.day_operation_count(self.cid,self.day,'ARS'),0)
            self.s.set_state(self.cid,self.cid,'reserve_edit',state_currency='ARS')
            self.assertTrue(bot.consume_finance_state(self.cid,self.cid,f'{r} 222 ARS',43))
            self.assertEqual(self.s.reserve_one(self.cid,'ARS',r)['label'],'Family')
    def test_summary_position_and_currency(self):
        self.s.add_transaction(self.cid,'one',self.day,Transaction(-12300,'ARS','sample_note',False),1)
        r=self.s.reserve_add(self.cid,'ARS','sample_reserve',10000)
        for after in (0,1):
            self.s.update_panel(self.cid,summary_after=after)
            for show in (0,1):
                self.s.set_operation_display(self.cid,'show_ars',show)
                d=ui.dashboard(self.s,self.cid,self.day,'ARS')[0]
                self.assertIn('1 Операций выбранного дня',d)
                self.assertEqual('123 ARS' in d,bool(show))
                for t,marker,operation in [(d,'На начало дня','sample_note'),(ui.month_finance_view(self.s,self.cid,self.day[:7],'ARS')[0],'Начало месяца','sample_note'),(ui.running_view(self.s,self.cid,self.day,'ARS')[0],'Начало:','sample_note'),(ui.article_report_view(self.s,self.cid,self.day,self.day,'ARS')[0],'Всего расходов','sample_note'),(ui.reserve_view(self.s,self.cid,'ARS')[0],'Заданный резерв','sample_reserve')]:
                    self.assertEqual(t.index(marker)>t.index(operation),bool(after))
        self.assertEqual(self.s.transaction_by_key(self.cid,'one')['note'],'sample_note')
    def test_edit_metadata_and_link_revision(self):
        parsed=bot._parse_edit_transaction('-20 ARS note 15 USD','ARS')[0]
        self.assertEqual((parsed.amount_minor,parsed.currency,parsed.note),(-2000,'ARS','note 15 USD'))
        key='fwd:100:1:123456';self.s.add_transaction(self.cid,key,self.day,Transaction(-200,'ARS','old',False),4)
        old=self.s.transaction_by_key(self.cid,key)
        self.s.replace_message_transactions(self.cid,key,[Transaction(-300,'ARS','new',False)],day=self.day,message_id=4)
        new=self.s.transaction_by_key(self.cid,key)
        self.assertEqual(new['uid'],old['uid']);self.assertEqual(new['revision'],old['revision']+1)
        self.assertTrue(self.s.verify_finance(self.cid)['ok'])
