import tempfile, unittest, time, copy
from unittest.mock import patch, Mock
from contextlib import closing
from pathlib import Path
import bot, google_menu as gm, google_auto as ga, reminder_bridge as rb
from storage import Storage
from finance_parser import Transaction
from panel_ui import PanelUI
from test_panel_2722 import TG
from forwarding_sql import ForwardEngine

class CopyTG(TG):
    def call(self,method,p=None,timeout=5):
        if method in ('copyMessage','forwardMessage'):
            self.calls.append((method,dict(p)));self.counter+=1
            self.messages[p['chat_id'],self.counter]={'text':'copy'}
            return {'message_id':self.counter}
        return super().call(method,p,timeout)

class Unified(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory();self.addCleanup(t.cleanup)
        self.s=Storage(t.name);self.a=441101;self.b=441102;self.c=441103;self.g=-441104;self.tg=CopyTG()
        for k,v in [('STORE',self.s),('TG',self.tg),('OWNER_ID',self.a),('PANEL_UI',PanelUI()),('MEGA',Mock(enabled=False)),('DELETE_INPUT_MESSAGES',False)]:
            p=patch.object(bot,k,v);p.start();self.addCleanup(p.stop)
        self.r=bot.system_routes();self.r.set_setting(self.a,'additional_owner_id',str(self.b))
        for cid in (self.a,self.b,self.c):
            bot.tenant_rules(cid).remember(cid,str(cid),'private');self.r.catalog_seen(cid,str(cid),'private')
        rules=bot.tenant_rules(self.a);bot.tenant_directory().claim(self.g,self.a,rules);rules.remember(self.g,'Group','supergroup')
        self.r.catalog_seen(self.g,'Group','supergroup')
        self.s.scope_resolver=bot.business_id;self.s.primary_resolver=lambda:self.a
        self.raw=self.s.physical_storage()
        self.tx=Transaction(-10000,'ARS','test',False)
    def enable(self):
        bot.set_screen(self.b,'business_modes')
        self.assertTrue(bot._switch_owner_scope(self.b,self.b,bot.OWNER_SHARED_ON))
        self.assertEqual(self.s.finance_id(self.b),self.a)
    def disable(self):
        bot.set_screen(self.b,'business_modes')
        self.assertTrue(bot._switch_owner_scope(self.b,self.b,bot.OWNER_SHARED_OFF))
        self.assertEqual(self.s.finance_id(self.b),self.b)
    def test_button_and_single_physical_ledger(self):
        day=bot.today()
        self.raw.add_transaction(self.b,'tg:%d:17'%self.b,day,self.tx,17)
        self.enable()
        self.assertEqual(self.s.day_operation_count(self.b,day,'ARS'),0)
        self.assertEqual(bot.store_message_finance(self.a,f'tg:{self.a}:22',day,[self.tx],22),1)
        self.assertEqual(bot.store_message_finance(self.b,f'tg:{self.b}:22',day,[self.tx],22),1)
        self.assertEqual(bot.store_message_finance(self.b,f'tg:{self.b}:22',day,[self.tx],22),0)
        self.assertEqual(self.raw.day_operation_count(self.a,day,'ARS'),2)
        self.assertEqual(self.s.day_operation_count(self.b,day,'ARS'),2)
        self.assertEqual(self.raw.day_operation_count(self.b,day,'ARS'),1)
        self.assertNotEqual(self.s.panel(self.b)['message_id'],self.s.panel(self.a)['message_id'])
        self.disable()
        self.assertEqual(self.s.day_operation_count(self.b,day,'ARS'),1)
        self.assertEqual(bot.store_message_finance(self.b,f'tg:{self.b}:22',day,[self.tx],22),0)
        self.assertEqual(self.s.source_event_rows(self.b,f'tg:{self.b}:22')[0]['amount_minor'],-10000)
    def test_categories_reserve_and_preferences(self):
        self.enable();cat=self.s.add_category(self.b,'Test','ARS')
        self.assertTrue(any(r['name']=='Test' for r in self.s.categories(self.a,'ARS')))
        self.s.reserve_add(self.b,'ARS','Test',10000)
        self.assertEqual(len(self.raw.reserve_config(self.a)),1)
        self.s.set_interface(self.a,'window_mode','same','finance')
        self.assertEqual(self.s.panel(self.b)['window_mode'],'same')
        self.s.set_interface(self.b,'keyboard_mode','auto','finance')
        self.assertEqual(self.s.panel(self.a)['keyboard_mode'],'auto')
        self.s.set_timer(self.b,'edit',60)
        self.assertEqual(self.s.timers(self.a)['edit'],60)
        self.s.set_state(self.b,self.b,'record_change')
        self.assertGreater(self.s.state_deadline(self.b,self.b),time.time()+55)
        self.assertIsNone(self.s.state(self.a,self.a))
        self.s.update_panel(self.b,operation_style=2)
        self.assertEqual(self.s.panel(self.a)['operation_style'],2)
        self.s.set_google_display(self.b,'google_people',3)
        self.assertEqual(self.s.google_display(self.a)[1],3)
        self.disable();self.assertEqual(self.s.timers(self.b)['edit'],120)
    def test_mirror_and_routed_copy_one_ledger(self):
        self.enable();day=bot.today()
        self.r.set_route(self.a,self.g,'finance',True)
        self.r.set_route(self.g,self.a,'finance',True)
        self.r.set_route(self.g,self.b,'finance',True)
        routes=bot.unified_routes(self.b)
        self.assertEqual({r['dest_chat']:r['finance_enabled'] for r in routes},{self.g:1,self.a:0})
        msg={'chat':{'id':self.b},'message_id':81,'text':'-100 ARS test'}
        bot.store_message_finance(self.b,f'tg:{self.b}:81',day,[self.tx],81)
        engine=ForwardEngine(self.r,self.s,self.tg)
        for r in routes:self.assertTrue(engine.deliver(msg,r,[self.tx],day))
        self.assertEqual(self.raw.day_operation_count(self.a,day,'ARS'),1)
        self.assertEqual(self.raw.day_operation_count(self.g,day,'ARS'),1)
        self.assertFalse(self.raw._file(self.b).is_file())
        row=self.s.message_transactions(self.a,f'tg:{self.b}:81')[0]
        self.s.edit_transaction_by_uid(self.a,row['uid'],Transaction(-20000,'ARS','changed',False),expected_revision=row['revision'])
        engine.propagate_finance_change(self.b,81,day=day,source_backed=True)
        self.assertEqual(self.raw.message_transactions(self.g,f'fwd:{self.b}:81:{self.g}')[0]['amount_minor'],-20000)
        self.assertIn('200',self.tg.messages[self.a,self.r.deliveries(self.b,81)[-1]['dest_message']]['text'])
        routes=bot.unified_routes(self.g)
        self.assertEqual({r['dest_chat']:r['finance_enabled'] for r in routes},{self.a:1,self.b:0})
        for r in routes:self.assertTrue(engine.deliver({'chat':{'id':self.g},'message_id':82},r,[self.tx],day))
        self.assertEqual(self.raw.day_operation_count(self.a,day,'ARS'),2)
        self.assertFalse(self.raw._file(self.b).is_file())
    def test_revoke_and_reassign(self):
        self.enable();self.s.set_state(self.b,self.b,'record_change')
        bot.change_additional_owner(self.c)
        self.assertEqual(self.s.finance_id(self.b),self.b);self.assertEqual(self.s.finance_id(self.c),self.c)
        self.assertFalse(bot.system_owner(self.b));self.assertIsNone(self.s.state(self.b,self.b))
        self.assertTrue(bot._switch_owner_scope(self.b,self.b,bot.OWNER_SHARED_ON))
        self.assertEqual(self.s.finance_id(self.b),self.b)
        self.r.set_setting(self.a,'additional_owner_id',str(self.b))
        self.assertEqual(self.s.finance_id(self.b),self.b)
    def test_google_scope(self):
        self.enable()
        self.assertEqual(ga.scope_for(bot,self.b),ga.scope_for(bot,self.a))
        self.r.set_setting(self.a,'google_mode_2_enabled','0')
        self.assertFalse(gm.mode_enabled(bot,self.b,2))
    def test_actual_lower_input_and_edited_message(self):
        day=bot.today()
        bot.set_screen(self.b,'business_modes')
        def msg(cid,mid,text):return {'chat':{'id':cid,'type':'private'},'from':{'id':cid},'message_id':mid,'text':text}
        bot.handle_message(msg(self.b,1,bot.OWNER_SHARED_ON))
        self.assertEqual(self.s.finance_id(self.b),self.a)
        bot.handle_message(msg(self.b,2,'💼 Финансы'))
        engine=ForwardEngine(self.r,self.s,self.tg)
        def schedule(m,tx,day,on_complete=None,routes=None):
            for route in routes or []:engine.deliver(m,route,tx,day)
            if on_complete:on_complete()
            return True
        with patch.object(bot,'chat_engine',return_value=engine),patch.object(engine,'schedule',side_effect=schedule):
            bot.handle_message(msg(self.b,77,'-100 ARS продукты'))
            bot.handle_message(msg(self.a,77,'-200 ARS транспорт'))
            self.assertEqual(self.s.day_operation_count(self.a,day,'ARS'),2)
            self.assertEqual(self.s.day_operation_count(self.b,day,'ARS'),2)
            with patch.object(bot,'_schedule_link_change') as update:
                bot.handle_edited_message(msg(self.b,77,'-300 ARS продукты'))
                update.assert_called_once()
            self.assertEqual(self.s.transaction_by_key(self.a,f'tg:{self.b}:77')['amount_minor'],-30000)
            self.assertEqual(self.s.transaction_by_key(self.b,f'tg:{self.a}:77')['amount_minor'],-20000)
            self.assertEqual({p['from_chat_id'] for method,p in self.tg.calls if method=='copyMessage'},{self.a,self.b})
        self.disable()
        bot.handle_edited_message(msg(self.b,77,'-400 ARS продукты'))
        self.assertEqual(self.raw.transaction_by_key(self.a,f'tg:{self.b}:77')['amount_minor'],-30000)
        self.assertIsNone(self.raw.transaction_by_key(self.b,f'tg:{self.b}:77'))
    def test_old_private_routes_are_paused_not_merged(self):
        self.r.set_route(self.b,self.g,'finance',True)
        self.r.set_route(self.g,self.b,'finance',True)
        self.enable()
        self.assertEqual({r['dest_chat'] for r in bot.unified_routes(self.b)},{self.a})
        self.assertEqual(bot.unified_routes(self.g),[])
        self.disable()
        self.assertEqual({r['dest_chat'] for r in bot.unified_routes(self.b)},{self.g})
        self.assertEqual({r['dest_chat'] for r in bot.unified_routes(self.g)},{self.b})
    def test_scope_persists_across_storage_restart(self):
        self.enable()
        from forwarding_sql import ForwardStore
        fresh=ForwardStore(self.s.root,self.a)
        self.assertEqual(fresh.owner_binding(),(self.b,self.b))
        self.assertTrue(fresh.was_shared_actor(self.b))
        self.disable()
        other=ForwardStore(self.s.root,self.a)
        self.assertEqual(other.owner_binding(),(self.b,0))
        self.assertTrue(other.was_shared_actor(self.b))
    def test_reminder_shared_wire_and_physical_effect(self):
        self.enable();self.s.update_panel(self.b,view_screen='reminder')
        sent=[]
        def request(raw):
            sent.append(raw)
            return {'ok':True,'effects':[{'method':'send_message','params':{'chat_id':self.a,'text':'Test'}}]}
        with patch.object(rb,'request',side_effect=request):
            self.assertTrue(rb.message(bot,{'chat':{'id':self.b,'type':'private'},'from':{'id':self.b},'message_id':42,'text':'/remind Test'}))
        self.assertEqual(sent[0]['message']['chat']['id'],self.a)
        self.assertEqual(sent[0]['message']['from']['id'],self.b)
        self.assertLess(sent[0]['message']['message_id'],0)
        self.assertEqual(self.tg.calls[-1][1]['chat_id'],self.b)

if __name__=='__main__':unittest.main()
