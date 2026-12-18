"""Regression checks for the approved 2.7.112 changes."""
import tempfile, unittest
from unittest.mock import patch, Mock
from datetime import datetime
from contextlib import ExitStack
from pathlib import Path
from finance_business import parse_financial_message, finance_input_issue
import bot, mini_app, google_weekly as weekly
from storage import Storage
from finance_parser import Transaction
from test_google_live_2724 import FakeSheets, CID, SID
DAY='2026-12-10'

class Parser(unittest.TestCase):
    def test_locale_and_first_number(self):
        for raw,amount,cc in [
          ('1 500 ARS продукты 2',-150000,'ARS'),('1\u202f500,50 ARS хлеб',-150050,'ARS'),
          ('1.234,56 USD',-123456,'USD'),('1,234.56 USD',-123456,'USD'),
          ('USD +100 оплата',10000,'USD'),('+USD 100',10000,'USD'),
          ('-€ 100',-10000,'EUR'),('100 USD возврат',-10000,'USD'),
          ('доход USD 100',10000,'USD'),('1000 ARS 2 шт',-100000,'ARS')]:
            with self.subTest(raw=raw):
                t,=parse_financial_message(raw);self.assertEqual((t.amount_minor,t.currency,t.ambiguous),(amount,cc,False))
        self.assertTrue(parse_financial_message('1 500 ARS продукты 2')[0].note.endswith('продукты 2'))
    def test_bad_and_ambiguous(self):
        for raw in ('12,,34','12.34.56','18.12.2026 5000 ARS'):
            self.assertEqual(parse_financial_message(raw),())
            self.assertEqual(finance_input_issue(raw),'Некорректный формат суммы')
        for raw in ('2 кг мяса 8000 ARS','12:30 встреча','2026-12-10 платеж 800'):
            txs=parse_financial_message(raw);self.assertTrue(txs[0].ambiguous)
            self.assertEqual(finance_input_issue(raw,txs),'Неоднозначная сумма')
        self.assertIsNone(finance_input_issue('без суммы'))
    def test_real_input_and_correction(self):
        with tempfile.TemporaryDirectory() as root,ExitStack() as stack:
            s=Storage(root);receipt=Mock()
            for k,v in [('STORE',s),('OWNER_ID',CID),('MEGA',Mock()),('deferred_call',receipt),('RESTORE_BUSY',set()),('RESTORE_ACTIVE_JOBS',{})]:
                stack.enter_context(patch.object(bot,k,v))
            def send(raw,edit=False,mid=1):
                msg={'chat':{'id':CID,'type':'private'},'from':{'id':CID,'first_name':'Test'},'date':int(datetime.fromisoformat(DAY+'T12:00:00-03:00').timestamp()),'message_id':mid,'text':raw}
                bot.handle_update({'edited_message' if edit else 'message':msg})
            key=f'tg:{CID}:1'
            send('2 кг мяса 8000 ARS');self.assertFalse(s.transaction_by_key(CID,key))
            self.assertTrue(any('Операция не записана' in str(c) for c in receipt.call_args_list))
            send('8 000 ARS мясо 2 кг',True)
            self.assertEqual(s.transaction_by_key(CID,key)['amount_minor'],-800000)
            send('12.34.56',True)
            self.assertEqual(s.transaction_by_key(CID,key)['amount_minor'],-800000)
            send('1 500,50 ARS рыба',mid=2)
            self.assertEqual(s.transaction_by_key(CID,f'tg:{CID}:2')['amount_minor'],-150050)
    def test_mini_create_requires_matching_confirmation(self):
        with tempfile.TemporaryDirectory() as root,ExitStack() as stack:
            s=Storage(root)
            for k,v in [('STORE',s),('OWNER_ID',CID),('MEGA',Mock()),('RESTORE_BUSY',set()),('RESTORE_ACTIVE_JOBS',{})]:
                stack.enter_context(patch.object(bot,k,v))
            rules=bot.tenant_rules(CID);rules.remember(CID,'private','private')
            def api(**params):
                f=mini_app.form_begin(bot,CID,CID,'edit')
                p={'action':'create','day':DAY,'currency':'ARS','text':'2 кг мяса 8000 ARS','request_id':'a'*32,'form_ticket':f['form_ticket'],'form_expires':f['expires'],**params}
                return mini_app.data(bot,CID,p)
            with self.assertRaisesRegex(ValueError,'Неоднозначная сумма'):api()
            with self.assertRaisesRegex(ValueError,'Неоднозначная сумма'):api(confirmed_amount='-800000',confirmed_currency='ARS')
            self.assertFalse(s.transaction_by_key(CID,f'web:{CID}:'+('a'*32)))
            api(confirmed_amount='-200',confirmed_currency='ARS')
            self.assertEqual(s.transaction_by_key(CID,f'web:{CID}:'+('a'*32))['amount_minor'],-200)
    def test_mini_preview_malformed_and_review(self):
        tx=mini_app._text_transaction(bot,{'text':'2 кг мяса 8000 ARS'},'ARS')
        self.assertTrue(tx.ambiguous)
        with self.assertRaisesRegex(ValueError,'Некорректный формат суммы'):
            mini_app._text_transaction(bot,{'text':'12.34.56'},'ARS')

class Google(unittest.TestCase):
    def test_currency_width_and_existing_format_migration(self):
        with tempfile.TemporaryDirectory() as root:
            s=Storage(root);r=FakeSheets()
            for name in ['еда','транспорт','дом','другое']:s.add_category(CID,name,'ARS')
            s.add_category(CID,'food','USD')
            s.add_transaction(CID,'ars',DAY,Transaction(-12300,'ARS','еда',False),1)
            s.add_transaction(CID,'usd',DAY,Transaction(-2000,'USD','food',False),2)
            def sync():weekly.sync_week(r,s,CID,SID,DAY,lambda:None,{})
            sync();g=next(iter(r.sheets.values()));d=g['data'];idx={v:k[0] for k,v in d.items() if k[1]==0}
            # Simulate an already exported v5 sheet with a wide USD separator.
            d[1,1]='display-v5:ars:0';d[idx['reserve:USD'],3]=55
            r.writes.clear();sync()
            self.assertEqual(d[1,1],'display-v6:ars:0')
            self.assertEqual(d[idx['reserve:USD'],3],55)
            fmt=[q['repeatCell'] for b in r.writes for q in b['requests'] if 'repeatCell' in q]
            for cc in ('ARS','USD'):
                row=idx['gap:'+cc+':'+DAY]-1
                orange=[q for q in fmt if q['range']['startRowIndex']==row and q['cell']['userEnteredFormat'].get('backgroundColor')==weekly.ORANGE]
                self.assertEqual(len(orange),1)
                width=max(c for (rr,c),v in d.items() if rr==idx['header:'+cc] and v)+1
                self.assertEqual(orange[0]['range']['endColumnIndex'],width)
                if cc=='USD':
                    self.assertTrue(any(q['range']['startRowIndex']==row and q['range']['startColumnIndex']==width and q['cell']['userEnteredFormat'].get('backgroundColor')==weekly.WHITE for q in fmt))
            r.writes.clear();sync();self.assertFalse(r.writes)

if __name__=='__main__':unittest.main()
