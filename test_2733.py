import tempfile,unittest,time, math
from unittest.mock import patch,Mock
from contextlib import closing
import bot, ui, usd_rate, google_auto as auto, google_sheets as gs, google_menu as gm, google_live as live, google_weekly as week, forwarding_ui as fu, forwarding_handlers as fh
from storage import Storage
from forwarding_sql import ForwardStore
from finance_parser import Transaction
from test_google_live_2724 import FakeSheets,CID,SID,DAY

class NewFeatures(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup);self.s=Storage(tmp.name);self.remote=FakeSheets()
        self.s.ensure_currency(CID,'ARS');self.s.update_panel(CID,currency='ARS',view_date=DAY)
        for name,value in [('STORE',self.s),('OWNER_ID',CID)]:
            p=patch.object(bot,name,value);p.start();self.addCleanup(p.stop)
        p=patch.object(bot,'render',return_value=True);p.start();self.addCleanup(p.stop)
        p=patch.object(bot.MEGA,'mark_dirty');p.start();self.addCleanup(p.stop)
        p=patch.object(usd_rate,'_quote',None);p.start();self.addCleanup(p.stop)
        for d in (auto.SESSIONS,auto.ALL_SESSIONS,auto.REQUESTS,auto.ALL_REQUESTS,auto.STATUS):d.clear();self.addCleanup(d.clear)
    def add(self,key,cc,amount):return self.s.add_transaction(CID,key,DAY,Transaction(amount,cc,'test',False),1)
    def test_remove_currency_and_first_transaction(self):
        self.s.ensure_currency(CID,'RUB');self.s.update_panel(CID,currency='RUB',view_screen='currencies')
        self.s.add_category(CID,'Еда','RUB')
        self.assertTrue(bot.handle_menu(CID,CID,'🗑 Убрать валюту с окна'))
        self.assertIn('🗑 Валюта RUB',str(ui.currency_remove_view(self.s,CID)[1]))
        self.assertTrue(bot.handle_menu(CID,CID,'🗑 Валюта RUB'))
        self.assertNotIn('RUB',self.s.currencies(CID));self.assertEqual(self.s.panel(CID)['currency'],'ARS')
        self.assertEqual(len(self.s.categories(CID,'RUB')),1)
        self.add('rub','RUB',0)
        self.assertIn('RUB',self.s.currencies(CID));self.assertNotIn('RUB',self.s.unused_currencies(CID))
        with self.assertRaises(ValueError):self.s.remove_unused_currency(CID,'RUB')
        with self.assertRaises(ValueError):self.s.remove_unused_currency(CID,'ARS')
    def test_reserve_batch_and_balance(self):
        entries=bot._reserve_list_payload('Имя1 1000 : Имя2 5.777 : 3000')
        self.assertEqual(entries,[('Имя1',100000),('Имя2',577700),('Сумма 3',300000)])
        self.s.reserve_replace(CID,'ARS',entries)
        self.assertTrue(self.s.reserve(CID,'ARS')['enabled']);self.assertEqual(self.s.reserve_config(CID),{'ARS':977700})
        self.add('in','ARS',500000);self.assertEqual(self.s.reserve_summary(CID,'ARS',500000)['available'],0)
        self.add('out','ARS',-700000);self.assertEqual(self.s.reserve(CID,'ARS')['effective'],0)
        self.add('in2','ARS',1500000);r=self.s.reserve(CID,'ARS');self.assertEqual(r['target'],977700);self.assertEqual(r['available'],322300)
        before=self.s.reserve(CID,'ARS')['entries'];self.s.reserve_replace(CID,'ARS',entries);self.assertEqual(before,self.s.reserve(CID,'ARS')['entries'])
        self.s.reserve_replace(CID,'USD',[('USD',50000)]);self.assertEqual(self.s.reserve_config(CID),{'ARS':977700,'USD':50000})
        self.assertIn('Гомонковые',ui.dashboard(self.s,CID,DAY,'ARS')[0]);self.assertIn('В обороте',ui.compact_balance_view(self.s,CID,DAY,'ARS')[0])
        self.s.set_reserve_enabled(CID,'ARS',False);self.assertEqual(self.s.reserve_config(CID)['ARS'],0)
    def test_invalid_batch_atomic(self):
        self.s.reserve_replace(CID,'ARS',[('a',100)])
        for value in ('a 100 : bad','a 0','foo 1,22,333'):
            with self.assertRaises(ValueError):bot._reserve_list_payload(value)
        self.assertEqual(self.s.reserve(CID,'ARS')['target'],100)
    def test_quote_and_failure(self):
        q=usd_rate.parse({'venta':1670,'compra':1650,'fechaActualizacion':'2026-11-26T20:00:00Z'})
        self.assertEqual(q[0],1670);self.assertIn('blue venta',usd_rate.label(q));self.assertIn('кэш',usd_rate.label((1670,q[1],time.time()-7200)))
        for val in (0,-1,float('nan'),float('inf')):
            with self.assertRaises(ValueError):usd_rate.parse({'venta':val})
        usd_rate._quote=q
        with patch.object(usd_rate.urllib.request,'urlopen',side_effect=OSError):
            with self.assertRaises(OSError):usd_rate.refresh()
        self.assertEqual(usd_rate.cached(),q)
    def test_all_sheet_rate_only(self):
        a=live.AllSheet(self.remote,SID,CID);q=(1670,'2026-11-26T20:00:00Z',time.time());a.update_rate(q,lambda:None)
        g=next(iter(self.remote.sheets.values()));self.assertEqual(g['data'][2,22],1670)
        self.remote.writes.clear();a.update_rate(q,lambda:None);self.assertFalse(self.remote.writes)
        self.add('op','ARS',100);usd_rate._quote=q
        self.assertTrue(any(kind=='rate' and row[1]==1670 for kind,row in gs.report_rows(self.s,CID,DAY,DAY)))
    def test_week_rate_reserve_keep_people(self):
        self.add('op','ARS',100000);self.s.reserve_replace(CID,'ARS',[('x',120000)]);usd_rate._quote=(1670,'2026-11-26T20:00:00Z',time.time())
        start=gs.period('thu',DAY)[0];sync=lambda:week.sync_week(self.remote,self.s,CID,SID,start,lambda:None,{})
        sync();g=next(iter(self.remote.sheets.values()));d=g['data'];i={v:r for (r,c),v in d.items() if c==0 and v}
        self.assertEqual(d[i['reserve:ARS'],3],1200);self.assertEqual(d[i['rate:ARS'],3],1670);self.assertEqual(d[i['working:ARS'],3],f'=D{i["cash:ARS"]}-D{i["reserve:ARS"]}');d[i['people:ARS'],3]=5
        self.remote.writes.clear();usd_rate._quote=(1680,'2026-11-27T20:00:00Z',time.time());self.s.set_reserve_enabled(CID,'ARS',False);sync()
        self.assertEqual(d[i['rate:ARS'],3],1680);self.assertEqual(d[i['reserve:ARS'],3],0);self.assertEqual(d[i['people:ARS'],3],5)
        self.assertFalse(any('insertDimension' in req or 'deleteDimension' in req for b in self.remote.writes for req in b['requests']))
        self.remote.writes.clear();sync();self.assertFalse(self.remote.writes)
    def test_scheduler_config_only(self):
        with patch.object(gm,'mode_enabled',return_value=True),patch.object(gm,'mode_guard'),patch.object(gs,'Client',return_value=self.remote):
            auto.sync_chat(bot,CID,SID,'week');self.remote.writes.clear()
            usd_rate._quote=(1670,'date',time.time());self.s.reserve_replace(CID,'ARS',[('x',100)])
            auto.sync_chat(bot,CID,SID,'week');self.assertTrue(self.remote.writes);self.remote.writes.clear()
            auto.sync_chat(bot,CID,SID,'week');self.assertFalse(self.remote.writes)
    def test_pair_titles_and_routing(self):
        r=ForwardStore(self.s.root,CID);r.remember(-101,'Дом & семья','group');r.remember(-102,'Расходы','group');r.set_route(-101,-102,'normal',True)
        text,kb=fu.pair_list(r);self.assertIn('Дом &amp; семья',text);self.assertIn('Расходы',text)
        button=kb['keyboard'][0][0]['text'];self.assertIn('Дом & семья',button);self.assertTrue(fh.is_forward_caption(button))
        self.s.update_panel(CID,view_screen='forward_pairs')
        with patch.object(bot,'system_routes',return_value=r):self.assertTrue(fh.handle_forward_menu(bot,CID,CID,button))
        self.assertEqual(self.s.panel(CID)['view_screen'],'forward_pair')
if __name__=='__main__':unittest.main()
