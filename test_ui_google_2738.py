import tempfile,unittest,sqlite3,shutil,json
from pathlib import Path
from contextlib import closing
from unittest.mock import patch
from storage import Storage
from finance_parser import Transaction
from test_google_live_2724 import FakeSheets,CID,SID
import bot,ui,google_sheets as gs,google_weekly as weekly,google_live as live,google_technical as tech
from critical_recovery import replay_one,seq_checkpoint
DAY='2026-11-26'
class Presentation(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory();self.addCleanup(t.cleanup);self.s=Storage(t.name)
        for k in range(12):self.s.add_transaction(CID,str(k),DAY,Transaction(-100050,'ARS',f'item_{k:02}',False),k+1)
    def test_order_before_paging_and_correct_running_balance(self):
        for asc in (False,True):
            self.s.update_panel(CID,operation_ascending=int(asc));want=list(range(1,13));want=want if asc else want[::-1]
            self.assertEqual([r['id'] for r in self.s.day_movements(CID,DAY,'ARS',ascending=asc)[0]],want)
            self.assertEqual([r['month_number'] for r in self.s.day_movements(CID,DAY,'ARS',limit=2,ascending=asc)[0]],want[:2])
            self.assertEqual([r['id'] for r in self.s.entries(CID,DAY,'ARS',1,limit=7,ascending=asc)[0]],want[7:])
            self.assertEqual([r['id'] for r in self.s.article_report(CID,DAY,DAY,'ARS',page=1,limit=7,ascending=asc)['entries']],want[7:])
            out=self.s.running_day(CID,DAY,'ARS',page=1,limit=7,ascending=asc)['rows'];self.assertEqual([r['id'] for r in out],want[7:]);self.assertTrue(all(r['after']==-100050*r['id'] for r in out))
            text,_=ui.operations_view(self.s,CID,DAY,'ARS');self.assertLess(text.index(f'item_{want[0]-1:02}'),text.index(f'item_{want[1]-1:02}'))
    def test_totals_and_menu(self):
        for after in (0,1):
            self.s.update_panel(CID,summary_after=after);text,kb,_=ui.dashboard(self.s,CID,DAY,'ARS',owner_id=CID)
            self.assertEqual(text.index('На начало дня')>text.index('Операций выбранного дня'),bool(after));self.assertIn('12.006',text);self.assertNotIn('12.006,00',text)
            labels=str(kb);self.assertNotIn('📤 Экспорт',labels);self.assertNotIn('♻️ Восстановить',labels);self.assertNotIn('📊 Google Excel',labels);self.assertIn('⚙️ Настройки',labels)
        self.assertEqual(ui.fmt_summary(-123456),'−1.234');self.assertEqual(self.s.summary(CID,DAY,'ARS')['closing'],-1200600)
        for peer in (None,object()):
            labels=str(ui.settings_view(peer,None)[1]);self.assertIn('📤 Экспорт',labels);self.assertIn('♻️ Восстановить',labels);self.assertIn('📊 Google Excel',labels)
    def test_switch_state_and_critical(self):
        with patch.object(bot,'STORE',self.s),patch.object(bot,'render'):
            bot.handle_menu(CID,CID,ui.OP_STYLE_HOME)
            for choices,field in ((ui.OP_ORDER_CHOICES,'operation_ascending'),(ui.OP_SUMMARY_CHOICES,'summary_after')):
                caption=next(iter(choices));bot.handle_menu(CID,CID,caption);bot.handle_menu(CID,CID,caption)
                self.assertEqual(self.s.panel(CID)[field],1)
            with closing(self.s.connect(CID,'ui')) as db:
                self.assertEqual(dict(db.execute("SELECT name,value FROM ui_preferences WHERE name IN ('operation_ascending','summary_after')")),{'operation_ascending':1,'summary_after':1})
                self.assertEqual(db.execute("SELECT COUNT(*) FROM critical_events WHERE table_name='ui_preferences' AND json_extract(row_json,'$.name') IN ('operation_ascending','summary_after')").fetchone()[0],2)
    def test_old_snapshot_migration_does_not_generate_journal(self):
        self.s.panel(CID);p=self.s._file(CID,'ui');copy=p.with_name('old.sqlite3')
        with closing(self.s.connect(CID,'ui')) as src,closing(sqlite3.connect(copy)) as dst:src.backup(dst)
        with closing(sqlite3.connect(copy)) as db:
            for (n,) in db.execute("SELECT name FROM sqlite_master WHERE type='trigger' AND (name LIKE '%operation_ascending%' OR name LIKE '%summary_after%')").fetchall():db.execute('DROP TRIGGER '+n)
            for n in ('operation_ascending','summary_after'):db.execute('ALTER TABLE panel DROP COLUMN '+n)
            db.execute("DELETE FROM ui_preferences WHERE name IN ('operation_ascending','summary_after')");db.commit();before=seq_checkpoint(db)
        replay_one(copy,'ui',[])
        with closing(sqlite3.connect(copy)) as db:self.assertEqual(seq_checkpoint(db),before);self.assertEqual(db.execute('SELECT operation_ascending,summary_after FROM panel').fetchone(),(0,0))
class Names(unittest.TestCase):
    def test_names_roundtrip(self):
        for a,b,w in [('2026-11-26','2026-12-02',True),('2026-12-31','2027-01-06',True),('2026-11-23','2026-11-29',False),('2026-11-01','2026-11-30',False),('2026-11-26','2026-11-26',False)]:
            title,old,kind=gs.operations_titles('scope',a,b,w);self.assertEqual(gs.operations_identity('scope',title),(kind,old));self.assertEqual(gs.operations_identity('scope',old),(kind,old));self.assertIsNone(gs.operations_identity('other',title))
        self.assertEqual(gs.period_title('2026-11-26','2026-12-02','thu'),'26.11-02.12.26 (чт-ср)')
        title,old,kind=gs.operations_titles('scope','','',all_data=True);self.assertEqual(gs.operations_identity('scope',title),(kind,old))
    def test_rename_keeps_gid_and_manual(self):
        with tempfile.TemporaryDirectory() as t:
            s=Storage(t);r=FakeSheets();scope=str(CID);guard=lambda:None
            weekly.sync_week(r,s,CID,SID,DAY,guard,{})
            g=next(iter(r.sheets.values()));gid=g['sheetId'];title,old,kind=gs.operations_titles(scope,DAY,'2026-12-02',True)
            g['title']=old;key=next(row for (row,col),v in g['data'].items() if col==0 and v=='people:ARS');g['data'][key,3]=7
            weekly.sync_week(r,s,CID,SID,DAY,guard,{})
            self.assertEqual(list(r.sheets),[gid]);self.assertEqual(g['title'],title);self.assertEqual(g['data'][key,3],7)
    def test_foreign_old_name_not_renamed(self):
        r=FakeSheets();title,old,kind=gs.operations_titles('scope',DAY,'2026-12-02',True)
        other=live.ManagedSheet(r,SID,'scope',old,'unrelated',['X']);r.writes.clear()
        with self.assertRaises(gs.GoogleError):live.ManagedSheet(r,SID,'scope',title,kind,[weekly.SEED],legacy_title=old)
        self.assertFalse(r.writes)
if __name__=='__main__':unittest.main()
