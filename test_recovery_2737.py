import json,sqlite3,shutil,tempfile,unittest,zipfile
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from storage import Storage
from forwarding_sql import ForwardStore
from finance_parser import Transaction
from mega_backup import MegaSnapshots
from mega_restore_v275 import restore_from_mega,ColdRestoreError,_checkpoint
from test_mega_cmd_2713 import FakeCMD
from test_google_live_2724 import FakeSheets,SID,CID
from test_bot_271 import FakeTG
import google_technical as tech,google_weekly as weekly,google_menu as gm,google_sheets as gs,restore,bot
from critical_sql import BUSINESS_TABLES
DAY='2026-11-26'

class Recovery(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory();self.addCleanup(t.cleanup);self.root=Path(t.name);self.local=self.root/'local';self.cloud=self.root/'cloud';self.cloud.mkdir();self.fake=FakeCMD(self.cloud);self.addCleanup(self.fake.close)
        self.store=Storage(self.local);self.forward=ForwardStore(self.local,CID);self.m=self.make()
    def make(self):
        obj=MegaSnapshots(self.local,environ={'MEGA_ENABLED':'1','MEGA_TRANSPORT':'megacmd','MEGA_BACKUP_DIR_mini':'test','MEGA_EMAIL':'test','MEGA_PASSWORD':'test'});obj._rc=self.fake;obj._rclone_env=self.fake.env;return obj
    def add(self,key,cc='ARS',cid=CID):self.store.add_transaction(cid,key,DAY,Transaction(100,cc,key,False),1)
    def cold(self):shutil.rmtree(self.local);result=restore_from_mega(self.make());self.store=Storage(self.local);self.forward=ForwardStore(self.local,CID);return result
    def test_durable_prefs_and_transient_exclusion(self):
        self.store.panel(CID);self.forward.set_setting(CID,'google_mode_1_enabled','1');self.add('base');self.m.snapshot()
        vals=dict(operation_style=7,operation_single_line=1,operation_line_width=24,operation_bold=1,peer_unit='мин',running_reserve=1,report_min=200,report_max=900,currency='USD',google_period_kind='month',google_period_start='2026-11-01',google_period_end='2026-11-30')
        self.store.update_panel(CID,**vals);self.store.update_panel(CID,message_id=123,inline_message_id=456,page=9,view_screen='record_delete_confirm');self.store.set_state(CID,CID,'delete_record');self.forward.set_setting(CID,'google_mode_1_enabled','0');self.m.flush_critical_once()
        self.cold();actual=self.store.panel(CID)
        self.assertEqual({k:actual[k] for k in vals},vals);self.assertIsNone(actual['message_id']);self.assertIsNone(actual['inline_message_id']);self.assertEqual(actual['view_screen'],'day');self.assertIsNone(self.store.state(CID,CID));self.assertEqual(self.forward.get_setting(CID,'google_mode_1_enabled'),'0')
    def test_ui_transient_does_not_increment(self):
        self.store.panel(CID);p=self.local/f'chat_{CID}/ui.sqlite3';before=_checkpoint(p)
        self.store.update_panel(CID,page=1,message_id=14,view_screen='categories');self.store.set_state(CID,CID,'new_category');self.assertEqual(_checkpoint(p),before)
        self.store.update_panel(CID,operation_style=7);seq=_checkpoint(p);self.assertEqual(seq,before+1);self.store.update_panel(CID,operation_style=7);self.assertEqual(_checkpoint(p),seq)
    def test_partial_restore_preserves_live_files(self):
        self.add('base');self.forward.set_setting(CID,'finance_mode','visible');self.store.update_panel(CID,operation_style=4);self.m.snapshot();self.forward.set_setting(CID,'finance_mode','silent');self.store.update_panel(CID,operation_style=7);self.m.flush_critical_once();self.add('local_only')
        for module in ('forwarding','ui'):(self.local/f'chat_{CID}/{module}.sqlite3').unlink()
        before=(self.local/f'chat_{CID}/finance.sqlite3').read_bytes();r=restore_from_mega(self.make());self.assertEqual(r['count'],2);self.assertTrue(r['local_preserved']);self.assertEqual((self.local/f'chat_{CID}/finance.sqlite3').read_bytes(),before)
        self.assertEqual(Storage(self.local).panel(CID)['operation_style'],7);self.assertEqual(ForwardStore(self.local,CID).get_setting(CID,'finance_mode'),'silent');self.assertIsNotNone(Storage(self.local).transaction_by_key(CID,'local_only'))
    def test_currency_used_then_deleted(self):
        self.store.ensure_currency(CID,'RUB');self.add('base');self.m.snapshot();self.add('rub','RUB');self.store.delete_transaction_by_key(CID,'rub');self.m.flush_critical_once();self.cold();self.assertNotIn('RUB',self.store.unused_currencies(CID));self.assertRaises(ValueError,self.store.remove_unused_currency,CID,'RUB')
        with closing(self.store.connect(CID)) as db:self.assertEqual(db.execute("SELECT balance_minor FROM currency_balances WHERE currency='RUB'").fetchone()[0],0)
    def test_new_module_independent_base(self):
        self.add('base');self.m.snapshot();stamp=self.m._active_stamp;new=CID+1;self.add('new',cid=new);self.store.update_panel(new,operation_style=6);self.forward.set_setting(new,'finance_mode','compact');self.m.flush_critical_once()
        self.assertEqual(self.m._active_stamp,stamp);self.assertTrue((self.cloud/'test/finance_2_6/module_bases_v1'/f'chat_{new}'/'finance').exists());self.add('delta',cid=new);self.store.update_panel(new,operation_style=7);self.m.flush_critical_once();self.cold();self.assertIsNotNone(self.store.transaction_by_key(new,'new'));self.assertIsNotNone(self.store.transaction_by_key(new,'delta'));self.assertEqual(self.store.panel(new)['operation_style'],7);self.assertEqual(self.forward.get_setting(new,'finance_mode'),'compact')
    def test_full_local_archive(self):
        self.add('base');self.forward.set_setting(CID,'finance_mode','compact');self.store.update_panel(CID,operation_style=7,message_id=555)
        archive=self.root/'backup.zip';out=self.root/'recovered';self.assertEqual(restore.export_full(self.local,archive),3);self.assertEqual(restore.import_full(archive,out),3);self.assertEqual(Storage(out).panel(CID)['operation_style'],7);self.assertIsNone(Storage(out).panel(CID)['message_id']);self.assertEqual(ForwardStore(out,CID).get_setting(CID,'finance_mode'),'compact');self.assertRaises(FileExistsError,restore.import_full,archive,out)
    def test_legacy_ui_snapshot_upgrade(self):
        self.store.update_panel(CID,operation_style=4);self.add('base');p=self.local/f'chat_{CID}/ui.sqlite3'
        # Mimic pre-2.7.37 UI schema, exactly no journal or preferences.
        with closing(sqlite3.connect(p)) as db:
            for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type='trigger'").fetchall():db.execute('DROP TRIGGER '+name)
            for table in ('ui_preferences','google_manual_cells','critical_events','google_tech_pending','google_tech_control'):db.execute('DROP TABLE '+table)
            db.commit()
        self.m.snapshot();self.store=Storage(self.local);self.store.update_panel(CID,operation_style=8,operation_bold=1);self.m.flush_critical_once();self.cold();self.assertEqual(self.store.panel(CID)['operation_style'],8);self.assertEqual(self.store.panel(CID)['operation_bold'],1)

class GoogleRecovery(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory();self.addCleanup(t.cleanup);self.root=Path(t.name);self.store=Storage(self.root/'db');self.forward=ForwardStore(self.store.root,CID);self.remote=FakeSheets();self.scope='test_'+str(CID)
        self.store.add_transaction(CID,'base',DAY,Transaction(300,'ARS','base',False),1);self.store.update_panel(CID,operation_style=8);self.forward.set_setting(CID,tech.KEY,'1')
    def guard(self):pass
    def baseline(self):
        modules={m:tech.Module((lambda m=m:self.forward.connect(CID) if m=='forwarding' else self.store.connect(CID,m)),self.remote,SID,self.scope,m) for m in BUSINESS_TABLES}
        for module in modules.values():
            for _ in range(100):
                if module.initial:break
                module.reconcile(self.guard)
            self.assertTrue(module.initial);module.drain(self.guard);self.assertIsNotNone(module.ready_seq)
        return modules
    def test_verified_tech_restore_and_delta(self):
        self.store.update_panel(CID,operation_style=7);self.store.reserve_add(CID,'ARS','Test',100);mods=self.baseline();self.store.update_panel(CID,operation_bold=1);mods['ui'].drain(self.guard)
        out=self.root/'restored';self.remote.writes.clear();tech.restore_verified(self.remote,SID,self.scope,CID,out);self.assertFalse(self.remote.writes)
        s=Storage(out);self.assertEqual(s.panel(CID)['operation_style'],7);self.assertEqual(s.panel(CID)['operation_bold'],1);self.assertEqual(s.transaction_by_key(CID,'base')['amount_minor'],300);self.assertEqual(s.reserve_config(CID).get('ARS'),0);
        with closing(s.connect(CID)) as db:self.assertEqual(db.execute('SELECT SUM(amount_minor) FROM reserve_entries').fetchone()[0],100)
        self.assertEqual(ForwardStore(out,CID).get_setting(CID,tech.KEY),'1')
    def test_bad_digest_and_in_progress_refused(self):
        mods=self.baseline();tab,cols,pks=mods['finance'].table('ledger');grid=self.remote.sheets[tab.sheet.gid]['data'];pos=next(iter(tab.index.values()))[0];grid[pos,cols.index('amount_minor')+2]='999'
        out=self.root/'corrupt';self.assertRaises(gs.GoogleError,tech.restore_verified,self.remote,SID,self.scope,CID,out);self.assertFalse(out.exists())
        mods['finance'].invalidate(self.guard);out=self.root/'unready';self.assertRaises(gs.GoogleError,tech.restore_verified,self.remote,SID,self.scope,CID,out);self.assertFalse(out.exists())
    def test_manual_cell_backup_and_restore(self):
        guard=lambda:None;weekly.sync_week(self.remote,self.store,CID,SID,DAY,guard,{},self.scope)
        g=next(iter(self.remote.sheets.values()));key=next(r for (r,c),v in g['data'].items() if c==0 and v=='people:ARS');g['data'][key,3]=4
        weekly.sync_week(self.remote,self.store,CID,SID,DAY,guard,{},self.scope)
        with closing(self.store.connect(CID,'ui')) as db:self.assertEqual(db.execute("SELECT value FROM google_manual_cells WHERE row_key='people:ARS'").fetchone()[0],4)
        self.baseline();out=self.root/'recovered';tech.restore_verified(self.remote,SID,self.scope,CID,out);s=Storage(out)
        self.remote.sheets.pop(g['sheetId']);weekly.sync_week(self.remote,s,CID,SID,DAY,guard,{},self.scope)
        g=next(g for g in self.remote.sheets.values() if g['title'].endswith(weekly.SUFFIX));key=next(r for (r,c),v in g['data'].items() if c==0 and v=='people:ARS');self.assertEqual(g['data'][key,3],4)

class Menu(unittest.TestCase):
    def test_navigation_dates_and_no_legacy_buttons(self):
        with tempfile.TemporaryDirectory() as t,patch.object(bot,'STORE',Storage(t)),patch.object(bot,'OWNER_ID',CID),patch.object(bot,'TG',FakeTG()),patch.object(gm,'target',return_value=SID),patch.object(bot,'today',return_value='2026-11-27'),patch.object(gs,'service_email',return_value='test@example.invalid'):
            bot.STORE.update_panel(CID,view_screen='google_mode2');gm.select(bot,CID,'thu',DAY,'2026-12-02')
            text,keys=gm.view(bot,CID,'google_mode2');labels=[x['text'] for row in keys['keyboard'] for x in row]
            nav=gm.nav_labels('thu',DAY,'2026-12-02');self.assertEqual([x['text'] for x in keys['keyboard'][0]],nav);self.assertNotIn('2 · Вчера',labels);self.assertNotIn('2 · Прошлый месяц',labels);self.assertIn('26.11–02.12.2026',text)
            self.assertTrue(gm.handle(bot,CID,CID,nav[0]));self.assertEqual(gm.selection(bot,CID)[1:],('2026-11-19','2026-11-25'));self.assertTrue(gm.handle(bot,CID,CID,nav[0]));self.assertEqual(gm.selection(bot,CID)[1:],('2026-11-19','2026-11-25'))
            self.assertTrue(gm.handle(bot,CID,CID,gm.nav_labels(*gm.selection(bot,CID))[1]));self.assertEqual(gm.selection(bot,CID)[1:],(DAY,'2026-12-02'))
            gm.handle(bot,CID,CID,'2 · Месяц');self.assertIn('Период: Ноябрь 2026',gm.view(bot,CID,'google_mode2')[0]);gm.handle(bot,CID,CID,'2 · Сегодня');self.assertIn('Период: 27.11.2026\n',gm.view(bot,CID,'google_mode2')[0]);self.assertTrue(bot._routing_control(nav[2]));bot.STORE.clear_state(CID,CID);self.assertEqual(gm.selection(bot,CID)[0],'today')

if __name__=='__main__':unittest.main()
