import os,tempfile,unittest,time
from unittest.mock import patch,Mock
from xml.etree import ElementTree as ET
import bot, google_menu as gm, google_sheets as gs, google_auto as auto, ui
from storage import Storage
from test_bot_271 import FakeTG
from test_google_live_2724 import CID,SID,FakeSheets
from finance_parser import Transaction
SID2='second_sheet_ID_1234567890'
USER=CID+1
class V32(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory();self.addCleanup(t.cleanup);self.store=Storage(t.name)
        for name,value in [('STORE',self.store),('OWNER_ID',CID),('TG',FakeTG())]:
            p=patch.object(bot,name,value);p.start();self.addCleanup(p.stop)
        p=patch.dict(os.environ,{'GOOGLE_SHEETS_SPREADSHEET_ID':SID,'GOOGLE_SHEETS_MODE2_SPREADSHEET_ID':SID2});p.start();self.addCleanup(p.stop)
        p=patch.object(gs,'service_email',return_value='bot@example.org');p.start();self.addCleanup(p.stop)
        p=patch.object(bot.MEGA,'mark_dirty');p.start();self.addCleanup(p.stop)
        for x in (auto.SESSIONS,auto.ALL_SESSIONS,auto.REQUESTS,auto.ALL_REQUESTS,auto.STATUS,auto.RUNNING,gm.LAST_REPORT):x.clear();self.addCleanup(x.clear)
        self.store.update_panel(CID,view_date='2026-11-26',currency='ARS')
    def test_owner_targets(self):
        self.assertEqual(gm.target(bot,CID,1),SID);self.assertEqual(gm.target(bot,CID,2),SID2)
        for sid in (SID,SID2):
            bot.tenant_rules(USER).set_setting(USER,gm.KEY,sid)
            with self.assertRaises(gs.GoogleError):gm.target(bot,USER)
        with patch.dict(os.environ,{'GOOGLE_SHEETS_MODE2_SPREADSHEET_ID':''}):
            self.assertEqual(gm.target(bot,CID,2),'');self.assertEqual(gm.target(bot,CID,1),SID)
        with patch.dict(os.environ,{'GOOGLE_SHEETS_MODE2_SPREADSHEET_ID':SID}):
            with self.assertRaises(gs.GoogleError):gm.target(bot,CID,2)
    def test_scheduler_uses_different_targets(self):
        with patch.object(auto.threading,'Thread') as thread:auto.run_once(bot)
        with patch.object(auto,'sync_chat') as sync:
            for call in thread.call_args_list:call.kwargs['target']()
            self.assertEqual([x.args for x in sync.call_args_list],[(bot,CID,SID,'all'),(bot,CID,SID2,'week')])
    def test_mode2_missing_does_not_use_first(self):
        with patch.dict(os.environ,{'GOOGLE_SHEETS_MODE2_SPREADSHEET_ID':''}),patch.object(auto.threading,'Thread') as thread:auto.run_once(bot)
        thread.assert_called_once();self.assertIn('google-all-',thread.call_args.kwargs['name'])
    def test_open_exact_sheet(self):
        gm.handle(bot,CID,CID,gm.MODE2)
        title=gm.selected_title(bot,CID,*gm.selection(bot,CID))
        self.assertIn('Операции',title)
        client=Mock();client.metadata.return_value={'sheets':[{'properties':{'title':'unrelated','sheetId':1}},{'properties':{'title':title,'sheetId':321}}]}
        results=[]
        with patch.object(gs,'Client',return_value=client),patch.object(gm,'_run',side_effect=lambda b,c,j,s,**kw:results.append(j())):
            gm.handle(bot,CID,CID,gm.OPEN_PERIOD)
        self.assertEqual(results,[gm.sheet_link(SID2,321)]);client.metadata.assert_called_once_with(SID2)
        client.metadata.return_value={'sheets':[]}
        with self.assertRaises(gs.GoogleError):gm.find_sheet(client,SID2,title)
    def test_manual_mode2_destination(self):
        gm.handle(bot,CID,CID,gm.MODE2);gm.handle(bot,CID,CID,'📅 Google · Сегодня')
        with patch.object(gm,'_run',side_effect=lambda b,c,j,s,**kw:j()),patch('google_weekly.sync_period',return_value=[gm.sheet_link(SID2,32)]) as sync,patch.object(gs,'Client'):
            gm.handle(bot,CID,CID,gm.APPLY)
        self.assertEqual(sync.call_args.args[3],SID2)
    def test_wizard_steps_and_retry(self):
        gm.handle(bot,USER,USER,gm.HOME);gm.handle(bot,USER,USER,gm.CONNECT)
        code=self.store.state(USER,USER)['record_uid'];self.assertEqual(len(code),20)
        for button,screen in [(gm.STEP_SHARE,'google_connect_share'),(gm.STEP_CODE,'google_connect_code'),(gm.STEP_LINK,'google_connect_link')]:
            gm.handle(bot,USER,USER,button);self.assertEqual(self.store.panel(USER)['view_screen'],screen)
        sheet='user_private_sheet_1234567890';old='old_private_sheet_1234567890'
        bot.tenant_rules(USER).set_setting(USER,gm.KEY,old)
        self.store.set_state(USER,USER,'google_link',record_uid=code,record_revision=int(time.time())-3600)
        with patch.object(gm,'_run',side_effect=lambda b,c,j,s,**kw:j()),patch.object(gs,'Client') as client:
            client.return_value.verify.side_effect=gs.GoogleError('no editor')
            with self.assertRaises(gs.GoogleError):gm.consume(bot,USER,USER,sheet)
            self.assertEqual(gm.target(bot,USER),old)
            client.return_value.verify.side_effect=None
            gm.consume(bot,USER,USER,sheet)
        self.assertEqual(gm.target(bot,USER),sheet)
    def test_bold_every_style(self):
        r=[dict(month_number=198,amount_minor=317300000,note='a<&b',category_name='')]
        for style in range(8):
            for single in (True,False):
                for bold in (0,1):
                    line=next(ui.operation_lines(r,style,single,40,bold));xml=ET.fromstring('<r>'+line+'</r>')
                    self.assertEqual(bool(xml.findall('b')),bool(bold),(style,single,bold,line))
                    self.assertFalse(xml.findall('.//code/b'));self.assertFalse(xml.findall('.//b/code'))
    def test_bold_switch_persistent_and_stale(self):
        with patch.object(bot,'render',return_value=True):
            bot.handle_menu(CID,CID,ui.OP_STYLE_HOME)
            bot.handle_menu(CID,CID,ui.OP_BOLD_OFF);bot.handle_menu(CID,CID,ui.OP_BOLD_OFF)
            self.assertEqual(Storage(self.store.root).panel(CID)['operation_bold'],1)
            self.assertIn(ui.OP_BOLD_ON,str(ui.operation_style_view(4,False,28,1)[1]))
            bot.handle_menu(CID,CID,ui.OP_BOLD_ON)
            self.assertEqual(self.store.panel(CID)['operation_bold'],0)
if __name__=='__main__':unittest.main()
