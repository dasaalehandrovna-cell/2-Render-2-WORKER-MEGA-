import unittest
import tempfile
from pathlib import Path
from unittest.mock import patch
import bot, ui, render_memory
from test_operations_stable_2766 import StableOperations

class BulkCancel(StableOperations):
    def test_buttons_always_at_top(self):
        for mode in ('lower','hybrid','inline'):
            self.open_mode(mode)
            _,kb=ui.operations_view(self.store,self.cid,self.day,'ARS')
            self.assertEqual([b['text'] for b in kb['keyboard'][0]],['🗑 Выбранные (0)','❌ Отмена удаления'])
    def test_cancel_without_deleting_all_modes(self):
        for mode in ('lower','hybrid','inline'):
            mid=self.open_mode(mode)
            off=ui.operation_caption_rows([self.rec])[0][2]
            if mode=='lower':self.message(off);self.message('❌ Отмена удаления')
            else:self.click(mid,off);self.click(mid,'❌ Отмена удаления');self.assertEqual(self.store.panel(self.cid)['message_id'],mid)
            self.assertEqual(self.store.bulk_candidates(self.cid,self.cid),[])
            self.assertIsNotNone(self.store.transaction_by_uid(self.cid,self.rec['uid']))
    def test_zero_selected_does_not_enter_confirm(self):
        mid=self.open_mode('inline');self.click(mid,'🗑 Выбранные (0)')
        self.assertEqual(self.store.panel(self.cid)['view_screen'],'operations')
        self.assertIn('Сначала выберите',self.tg.messages[self.cid,mid]['text'])
    def test_other_navigation_discards_selection_and_confirm(self):
        for confirm in (False,True):
            mid=self.open_mode('inline');self.click(mid,ui.operation_caption_rows([self.rec])[0][2])
            if confirm:self.click(mid,'🗑 Выбранные (1)')
            self.click(mid,'⬅️ К дню')
            self.assertEqual(self.store.bulk_candidates(self.cid,self.cid),[])
            self.assertIsNone(self.store.state(self.cid,self.cid))
            bot.set_screen(self.cid,'operations');self.assertIn('Выбранные (0)',str(self.markup(self.store.panel(self.cid)['message_id'])))
            self.message('✅ Удалить выбранное')
            self.assertIsNotNone(self.store.transaction_by_uid(self.cid,self.rec['uid']))
    def test_edit_discards_selection(self):
        mid=self.open_mode('inline');_,edit,off=ui.operation_caption_rows([self.rec])[0]
        self.click(mid,off);self.click(mid,edit)
        self.assertEqual(self.store.bulk_candidates(self.cid,self.cid),[])
        self.assertEqual(self.store.state(self.cid,self.cid)['action'],'record_change')
        self.assertIn('Выбранные (0)',str(self.markup(mid)))
    def test_plain_input_clears_confirmation(self):
        mid=self.open_mode('inline');self.click(mid,ui.operation_caption_rows([self.rec])[0][2]);self.click(mid,'🗑 Выбранные (1)')
        self.message('обычный текст')
        self.assertEqual(self.store.bulk_candidates(self.cid,self.cid),[])
        self.assertIsNone(self.store.state(self.cid,self.cid))
        self.assertEqual(self.store.panel(self.cid)['view_screen'],'operations')
        self.assertIn('Выбранные (0)',str(self.markup(mid)))

class MemoryBreakdown(unittest.TestCase):
    def test_cgroup_breakdown(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);cg=root/'cg';cg.mkdir();proc=root/'proc';(proc/'self').mkdir(parents=True)
            for name,value in {'memory.current':'125829120','memory.max':'536870912','memory.stat':'anon 83886080\nfile 31457280\nkernel 10485760\nshmem 1048576\n'}.items():(cg/name).write_text(value)
            (proc/'self/status').write_text('VmRSS: 1024 kB\nThreads: 8\n')
            snapshot=render_memory.snapshot(cg,proc)
            self.assertEqual(snapshot['threads'],8)
            self.assertEqual(snapshot['memory_stat']['file'],31457280)
            with patch.object(render_memory,'snapshot',return_value=snapshot):
                text=render_memory.view('rcd',{'Панели чатов':12})
            self.assertIn('Анонимная память: 80.0 МиБ',text);self.assertIn('Файловый кэш (вкл. shmem): 30.0 МиБ',text);self.assertIn('Потоков Python: 8',text);self.assertIn('Панели чатов: 12',text)
