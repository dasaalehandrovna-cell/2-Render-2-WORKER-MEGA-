import tempfile,unittest,re
from unittest.mock import patch
from storage import Storage
from finance_parser import Transaction
import bot,ui

class UI(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory();self.addCleanup(t.cleanup);self.s=Storage(t.name);self.c=12345;self.s.update_panel(self.c,view_date='2026-11-28',currency='ARS')
    def labels(self,kb):return [b['text'] for row in kb['keyboard'] for b in row]
    def test_month_pages_no_omissions(self):
        for i in range(210):self.s.add_transaction(self.c,str(i),f'2026-11-{i%28+1:02}',Transaction(-12345,'ARS',f'ITEM{i:03} '+('длинное описание '*5),False),i+1)
        offset=0;seen=[];previous=[]
        while True:
            text,kb=ui.month_finance_view(self.s,self.c,'2026-11','ARS',offset)
            self.assertLess(len(text),4096);seen.extend(re.findall(r'ITEM\d{3}',text));self.assertNotIn('123,45',text)
            if offset:previous.append(next(x for x in self.labels(kb) if x.startswith('◀️ Записи месяца')))
            nxt=next((x for x in self.labels(kb) if x.startswith('Записи месяца ▶️')),None)
            if not nxt:break
            new=int(nxt.rsplit(' ',1)[-1]);self.assertGreater(new,offset);offset=new
        self.assertEqual(len(seen),210);self.assertEqual(len(set(seen)),210);self.assertTrue(previous)
    def test_menu_and_running(self):
        self.s.add_transaction(self.c,'a','2026-11-28',Transaction(12345,'ARS','описание очень длинное',False),1)
        text,kb,_=ui.dashboard(self.s,self.c,'2026-11-28','ARS',owner_id=self.c)
        self.assertNotIn('🔁 Пересылка',self.labels(kb));self.assertNotIn('💰 Финансы чатов',self.labels(kb));self.assertEqual(ui.fmt(12345),'123')
        _,kb=ui.operations_view(self.s,self.c,'2026-11-28','ARS');self.assertEqual(self.labels(kb).count('📅 Календарь'),1)
        with patch.object(bot,'STORE',self.s),patch.object(bot,'render'),patch.object(bot,'can_manage',return_value=True),patch.object(bot,'OWNER_ID',self.c):
            bot.handle_menu(self.c,self.c,ui.INTERFACE_HOME);p=self.s.panel(self.c)
            self.assertEqual(p['view_screen'],'interface');self.assertNotIn('🔀 Гибрид',self.labels(ui.interface_view(p)[1]))
            bot.handle_menu(self.c,self.c,'⏰ Интерфейс напоминалки');p=self.s.panel(self.c);self.assertEqual(p['view_screen'],'interface_module');self.assertEqual(p['interface_module'],'reminder')
            bot.handle_menu(self.c,self.c,'🔀 Гибрид');self.assertEqual(self.s.panel(self.c)['interface_mode'],'hybrid')
            self.s.update_panel(self.c,view_screen='running');bot.handle_menu(self.c,self.c,ui.switch_caption('Описание в строку',False))
            self.assertEqual(self.s.panel(self.c)['running_single_line'],1)
            text,kb=ui.running_view(self.s,self.c,'2026-11-28','ARS');self.assertRegex(text,r'#1 123 .+ \(123\)')
        self.assertEqual(self.s.summary(self.c,'2026-11-28','ARS')['closing'],12345)

if __name__=='__main__':unittest.main()
