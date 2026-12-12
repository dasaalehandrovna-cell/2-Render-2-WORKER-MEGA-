import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import bot
import ui
from storage import Storage
from mega_backup import MegaSnapshots

class MegaMenu272Tests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store=Storage(Path(self.temp.name))
        self.cid=1234567

    def test_sqlite_column_and_allowed_fields_agree(self):
        db=self.store.connect(self.cid,'ui')
        try:
            fields={x[1] for x in db.execute('PRAGMA table_info(panel)')}
            self.assertIn('mega_page',fields)
        finally:db.close()
        self.store.update_panel(self.cid,view_screen='mega_list',mega_page=3)
        p=self.store.panel(self.cid)
        self.assertEqual((p['view_screen'],p['mega_page']),('mega_list',3))
        with self.assertRaises(ValueError):self.store.update_panel(self.cid,unexpected_field=33)

    def test_open_mega_files_button_no_webhook_exception(self):
        with patch.object(bot,'STORE',self.store), patch.object(bot,'OWNER_ID',self.cid), \
             patch.object(bot,'render') as render, patch.object(bot,'_refresh_mega_browser') as refresh:
            self.assertTrue(bot.handle_menu(self.cid,self.cid,'📂 Файлы MEGA'))
            p=self.store.panel(self.cid)
            self.assertEqual(p['view_screen'],'mega_list')
            self.assertEqual(p['mega_page'],0)
            render.assert_called()
            refresh.assert_called_once_with(self.cid)

    def test_mega_pagination_and_folder_navigation(self):
        mega=MegaSnapshots(Path(self.temp.name),environ={'MEGA_ENABLED':'1','MEGA_BACKUP_DIR_mini':'/test-backups'})
        mega.browser_files=[{'is_dir':True,'path':'finance_2_6','name':'finance_2_6','size':0,'time':''}]
        with patch.object(bot,'STORE',self.store), patch.object(bot,'OWNER_ID',self.cid), \
             patch.object(bot,'MEGA',mega), patch.object(bot,'render'), \
             patch.object(bot,'_refresh_mega_browser'):
            self.store.update_panel(self.cid,view_screen='mega_list',mega_page=0)
            self.assertTrue(bot.handle_menu(self.cid,self.cid,'📁 MEGA 1 · finance_2_6'))
            self.assertEqual(mega.browser_dir,'finance_2_6')
            self.assertEqual(self.store.panel(self.cid)['mega_page'],0)
            self.assertTrue(bot.handle_menu(self.cid,self.cid,'MEGA ▶️'))
            self.assertEqual(self.store.panel(self.cid)['mega_page'],1)
            self.assertTrue(bot.handle_menu(self.cid,self.cid,'◀️ MEGA'))
            self.assertEqual(self.store.panel(self.cid)['mega_page'],0)
            self.assertTrue(bot.handle_menu(self.cid,self.cid,'⬆️ MEGA'))
            self.assertEqual(mega.browser_dir,'')

    def test_megalist_view_bottom_buttons(self):
        status={'active':True,'remote_dir':'TelegramBotBackupsMini_1','pending':0,'full_last':0}
        files=[{'path':'finance_2_6','name':'finance_2_6','is_dir':True,'size':0,'time':''}]
        txt,markup=ui.mega_settings_view(status,files,False,0,'',1)
        self.assertIn('finance_2_6',txt)
        self.assertTrue(any('📁 MEGA 1' in b['text'] for row in markup['keyboard'] for b in row))

    def test_remote_path_from_render_env_only(self):
        env={'MEGA_ENABLED':'1'}
        missing=MegaSnapshots(Path(self.temp.name),environ=env)
        self.assertEqual(missing.remote_dir,'')
        self.assertEqual(missing.dir_source,'NOT_CONFIGURED')
        self.assertFalse(missing._setup())
        self.assertEqual(missing.setup_problem,'MEGA_BACKUP_DIR_REQUIRED')
        configured=MegaSnapshots(Path(self.temp.name),environ={
            'MEGA_ENABLED':'1','MEGA_BACKUP_DIR_mini':'/chosen-on-render'})
        self.assertEqual(configured.remote_dir,'chosen-on-render')
        self.assertEqual(configured.dir_source,'MEGA_BACKUP_DIR_mini')
        # Do not rewrite an explicit Render setting based on the bot name.
        other=MegaSnapshots(Path(self.temp.name),environ={
            'MEGA_ENABLED':'1','MEGA_BACKUP_DIR_mini':'/TelegramBotBackupsMini_2'})
        self.assertEqual(other.remote_dir,'TelegramBotBackupsMini_2')
        specific=MegaSnapshots(Path(self.temp.name),environ={
            'MEGA_ENABLED':'1','MEGA_BACKUP_DIR_mini':'/shared',
            'MEGA_BACKUP_DIR_MINI_1':'/my-only-folder'})
        self.assertEqual(specific.remote_dir,'my-only-folder')
        self.assertEqual(specific.dir_source,'MEGA_BACKUP_DIR_MINI_1')
        with self.assertRaises(ValueError):
            MegaSnapshots(Path(self.temp.name),environ={
                'MEGA_ENABLED':'1','MEGA_BACKUP_DIR_mini':'../../unsafe'})

if __name__=='__main__':unittest.main()
