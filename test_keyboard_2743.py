import tempfile,unittest,sqlite3,json,gzip
from pathlib import Path
from contextlib import closing
from unittest.mock import patch
from storage import Storage
from panel_ui import PanelUI,KEYBOARD_PHRASES
from test_panel_2722 import TG
from critical_recovery import replay_one,seq_checkpoint
import bot,ui

class KeyboardModes(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory();self.addCleanup(t.cleanup);self.root=Path(t.name)
        self.store=Storage(self.root/'data');self.cid=1234;self.tg=TG()
        for n,v in [('STORE',self.store),('TG',self.tg),('PANEL_UI',PanelUI())]:
            p=patch.object(bot,n,v);p.start();self.addCleanup(p.stop)
    def test_modes_and_carrier(self):
        self.store.set_interface(self.cid,'window_mode','same');kb=ui.keyboard([['🏠 Сегодня']]);mid=bot.panel_write(self.cid,'A',kb)
        for mode,expected in [('manual',(False,False)),('persistent',(True,False)),('auto',(False,True))]:
            self.store.set_keyboard_mode(self.cid,mode)
            self.assertEqual(bot.panel_write(self.cid,'B',kb),mid)
            dock=self.store.panel(self.cid)['inline_message_id'];m=self.tg.messages[self.cid,dock]
            self.assertEqual(m['text'],'⌨️')
            self.assertTrue(any('<i>'+phrase+'</i>' in self.tg.messages[self.cid,mid]['text'] for phrase in KEYBOARD_PHRASES))
            self.assertEqual(tuple(m['reply_markup'][k] for k in ('is_persistent','one_time_keyboard')),expected)
            self.assertEqual(len(self.tg.messages),2)
        self.tg.calls.clear();bot.panel_write(self.cid,'C',kb)
        self.assertEqual([m for m,p in self.tg.calls],['editMessageText'])
        new=bot.panel_write(self.cid,'D',kb,bump=True);self.assertGreater(new,mid)
        self.assertEqual(len(self.tg.messages),2)
        self.assertEqual(self.store.panel(self.cid+1)['keyboard_mode'],'manual')
    def test_menu_routes(self):
        for peer,group in [(None,False),(object(),False),(None,True)]:
            self.assertIn(ui.KEYBOARD_HOME,str(ui.settings_view(peer,None,group)[1]))
        with patch.object(bot,'can_manage',return_value=True),patch.object(bot,'render'):
            self.assertTrue(bot.handle_menu(self.cid,self.cid,ui.KEYBOARD_HOME))
            self.assertEqual(self.store.panel(self.cid)['view_screen'],'keyboard_mode')
            for label,mode in ui.KEYBOARD_MODES.items():
                self.assertTrue(bot._routing_control(label))
                self.assertTrue(bot.handle_menu(self.cid,self.cid,label))
                self.assertEqual(self.store.panel(self.cid)['keyboard_mode'],mode)
                self.assertIn('✅ '+label,str(ui.keyboard_mode_view(mode)[1]))
    def test_phrases(self):
        self.assertEqual(len(KEYBOARD_PHRASES),200);self.assertEqual(len(set(KEYBOARD_PHRASES)),200)
        self.assertTrue(all(1<=len(p.split())<=3 for p in KEYBOARD_PHRASES))
    def test_recovery_scalar(self):
        self.store.panel(self.cid);base=self.root/'base.sqlite3'
        with closing(self.store.connect(self.cid,'ui')) as src,closing(sqlite3.connect(base)) as dst:src.backup(dst)
        with closing(sqlite3.connect(base)) as db:cursor=seq_checkpoint(db)
        self.store.set_keyboard_mode(self.cid,'auto');self.store.set_keyboard_mode(self.cid,'auto')
        with closing(self.store.connect(self.cid,'ui')) as db:
            events=[{'seq':i,'table':t,'action':a,'key':json.loads(k),'row':json.loads(r),'utc':u} for i,t,a,k,r,u in db.execute('SELECT id,table_name,action,key_json,row_json,recorded_at FROM critical_events WHERE id>? ORDER BY id',(cursor,))]
        self.assertEqual(len(events),1)
        tail=self.root/'tail.gz'
        with gzip.open(tail,'wt') as f:json.dump({'kind':'pereprava_critical_rows_v1','chat_id':self.cid,'module':'ui','events':events},f)
        self.assertEqual(replay_one(base,'ui',[tail]),1)
        with closing(sqlite3.connect(base)) as db:self.assertEqual(db.execute("SELECT value FROM ui_preferences WHERE name='keyboard_mode'").fetchone()[0],'auto')
        self.assertEqual(Storage(self.store.root).panel(self.cid)['keyboard_mode'],'auto')

if __name__=='__main__':unittest.main()
