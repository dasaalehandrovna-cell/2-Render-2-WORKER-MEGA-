import json, tempfile, unittest, zipfile
from unittest.mock import patch, Mock
from storage import Storage
from panel_ui import PanelUI
from finance_parser import Transaction
from test_panel_2722 import TG
import bot, forwarding_handlers as fh, google_menu as gm, google_auto as ga, reminder_bridge as rb

class CoOwners(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory();self.addCleanup(t.cleanup)
        self.s=Storage(t.name);self.tg=TG();self.a=441001;self.b=441002;self.c=441003;self.g=-441004;self.h=-441005;self.x=-441006
        for k,v in [('STORE',self.s),('TG',self.tg),('OWNER_ID',self.a),('PANEL_UI',PanelUI())]:
            p=patch.object(bot,k,v);p.start();self.addCleanup(p.stop)
        self.r=bot.system_routes();self.r.set_setting(self.a,'additional_owner_id',str(self.b))
        for cid in (self.a,self.b,self.c):bot.tenant_rules(cid).remember(cid,str(cid),'private')
        for gid,owner in ((self.g,self.a),(self.h,self.b),(self.x,self.c)):
            rules=bot.tenant_rules(owner);bot.tenant_directory().claim(gid,owner,rules);rules.remember(gid,str(gid),'supergroup')
    def test_equal_roles_group_scope_and_no_identity_alias(self):
        for owner in (self.a,self.b):
            self.assertTrue(bot.system_private(owner,owner));self.assertTrue(bot.auth(owner))
            for gid in (self.g,self.h):self.assertTrue(bot.can_manage(gid,owner,'supergroup'))
            self.assertFalse(bot.can_manage(self.x,owner,'supergroup'))
        self.assertFalse(bot.system_owner(self.c));self.assertFalse(bot.can_manage(self.g,self.c,'supergroup'))
        self.assertFalse(bot.can_manage(self.a,self.b,'private'))
        self.assertEqual(bot.chat_owner(self.h),self.b);self.assertEqual(bot.chat_owner(self.g),self.a)
        self.assertIs(bot.tenant_peer(self.b),bot.PEER)
    def test_system_settings_and_routes_visible_both(self):
        for owner in (self.a,self.b):
            bot.set_screen(owner,'settings');mid=self.s.panel(owner)['message_id']
            self.assertIn('MEGA',self.tg.messages[owner,mid]['text'])
            self.assertIn('Второй сервер',str(self.tg.messages))
            self.assertTrue(bot.handle_menu(owner,owner,'🧠 Память',chat_type='private'))
            self.assertEqual(self.s.panel(owner)['view_screen'],'memory')
            self.assertTrue(fh.handle_forward_menu(bot,owner,owner,'/forward'))
            self.assertTrue(fh.handle_forward_menu(bot,owner,owner,'👤 Доп. владелец'))
            self.assertEqual(self.s.panel(owner)['view_screen'],'forward_owner')
        self.assertFalse(fh.handle_forward_menu(bot,self.c,self.c,'/forward'))
    def test_revocation_no_restart_and_stale_form(self):
        bot.set_screen(self.b,'forward_owner')
        self.r.set_setting(self.a,'additional_owner_id','0')
        self.assertFalse(bot.system_owner(self.b));self.assertFalse(bot.can_manage(self.g,self.b,'group'))
        self.assertTrue(bot.can_manage(self.h,self.b,'group'));self.assertFalse(bot.can_manage(self.h,self.a,'group'))
        self.assertFalse(fh.handle_forward_menu(bot,self.b,self.b,str(self.c)))
        bot.handle_message({'chat':{'id':self.b,'type':'private'},'from':{'id':self.b},'message_id':909,'text':str(self.c)})
        self.assertEqual(self.s.panel(self.b)['view_screen'],'day')
        self.assertEqual(self.s.day_operation_count(self.b,bot.today(),'ARS'),0)
    def test_google_same_targets_different_namespace(self):
        with patch.object(gm.gs,'owner_target',side_effect=lambda n=1:'owner_sheet_'+str(n)):
            for n in (1,2):self.assertEqual(gm.target(bot,self.a,n),gm.target(bot,self.b,n))
            self.assertEqual(gm.target(bot,self.c),'')
        self.assertNotEqual(ga.scope_for(bot,self.a),ga.scope_for(bot,self.b))
    def test_reminder_targets_both_domains(self):
        for owner in (self.a,self.b):
            self.assertEqual({x['id'] for x in rb.target_scope(bot,owner,owner)},{self.a,self.b,self.g,self.h})
        self.assertEqual({x['id'] for x in rb.target_scope(bot,self.c,self.c)},{self.c,self.x})
    def test_export_both_scope_and_no_third_party(self):
        for cid in (self.a,self.b,self.c,self.g,self.h,self.x):self.s.add_transaction(cid,'one',bot.today(),Transaction(-100,'ARS','test',False),1)
        def capture(cid,name,path,**kwargs):
            with zipfile.ZipFile(path) as z:self.assertEqual(set(json.loads(z.read('manifest.json'))['chat_ids']),{self.a,self.b,self.g,self.h})
        with patch.object(bot,'TG',Mock(send_document_from_path=Mock(side_effect=capture))),patch.object(bot,'MEGA',Mock(enabled=False)),patch.object(bot.reminders,'configured',return_value=False):
            self.assertTrue(bot.export_business_archive(self.a,self.a));self.assertTrue(bot.export_business_archive(self.b,self.b))
    def test_second_can_replace_self_without_root_change(self):
        bot.set_screen(self.b,'forward_owner');self.assertTrue(fh.handle_forward_menu(bot,self.b,self.b,str(self.c)))
        self.assertFalse(bot.system_owner(self.b));self.assertTrue(bot.system_owner(self.c));self.assertTrue(bot.system_owner(self.a))
        self.assertEqual(bot.OWNER_ID,self.a);self.assertEqual(self.s.panel(self.b)['view_screen'],'day')

if __name__=='__main__':unittest.main()
