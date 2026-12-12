import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree
import bot
import ui
from finance_parser import Transaction
from storage import Storage

class OperationStyles(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.s=Storage(self.tmp.name);self.cid=765123;self.day='2026-11-26'

    def test_seven_distinct_formats_and_escaping(self):
        rows=[dict(month_number=198,amount_minor=317300000,note='курс <1670> & текст',category_name='',ambiguous=False),
              dict(month_number=199,amount_minor=-97690000,note='холодильник\nстрока',category_name='Дом & быт',ambiguous=True),
              dict(month_number=200,amount_minor=0,note='',category_name='',ambiguous=False)]
        outputs=[]
        for style in range(1,8):
            with self.subTest(style=style):
                out=''.join(ui.operation_lines(rows,style));outputs.append(out)
                visible=''.join(ElementTree.fromstring('<root>'+out+'</root>').itertext())
                for token in ('#198','#199','#200','курс <1670> & текст','холодильник строка','Дом & быт','неясное число','Без описания','⚪'):
                    self.assertIn(token,visible)
                self.assertIn('3.173.000' if style>=4 else '3 173 000',visible)
                self.assertIn('976.900' if style>=4 else '976 900',visible)
        self.assertEqual(len(set(outputs)),7)

    def test_fraction_and_alignment(self):
        rows=[dict(month_number=1,amount_minor=317300040,note='a'),dict(month_number=200,amount_minor=-690000,note='b')]
        for style in (5,7):
            parsed=[ElementTree.fromstring('<root>'+line+'</root>').find('code').text for line in ui.operation_lines(rows,style)]
            self.assertEqual(parsed[0].rfind('│'),parsed[1].rfind('│'))
            self.assertIn('3.173.000',parsed[0]);self.assertIn('6.900',parsed[1])

    def test_default_and_persistence_isolated_chat_and_currency(self):
        self.assertEqual(self.s.panel(self.cid)['operation_style'],4)
        self.s.update_panel(self.cid,operation_style=2,currency='ARS')
        self.s.switch_currency_panel(self.cid,'USD')
        self.assertEqual(Storage(self.tmp.name).panel(self.cid)['operation_style'],2)
        self.assertEqual(self.s.panel(self.cid+1)['operation_style'],4)

    def test_migration_existing_panel(self):
        self.s.panel(self.cid)
        with sqlite3.connect(self.s._file(self.cid,'ui')) as db:
            # Reproduce the historical schema, before durable UI preferences existed.
            for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type='trigger'").fetchall():
                db.execute('DROP TRIGGER '+name)
            for table in ('ui_preferences','google_manual_cells','critical_events','google_tech_pending','google_tech_control'):
                db.execute('DROP TABLE IF EXISTS '+table)
            db.execute('ALTER TABLE panel DROP COLUMN operation_style')
            db.execute("UPDATE panel SET currency='USD',message_id=99")
        panel=Storage(self.tmp.name).panel(self.cid)
        self.assertEqual((panel['currency'],panel['message_id'],panel['operation_style']),('USD',99,4))

    def test_dashboard_selection_keeps_finance_and_limits(self):
        for i in range(80):
            self.s.add_transaction(self.cid,f'e{i}',self.day,Transaction(-123400,'ARS','описание <&>'*8,False),i+1)
        summary=self.s.summary(self.cid,self.day,'ARS')
        for style in range(1,8):
            self.s.update_panel(self.cid,operation_style=style)
            out,_,_=ui.dashboard(self.s,self.cid,self.day,'ARS')
            ElementTree.fromstring('<root>'+out+'</root>')
            self.assertLess(len(out),4096)
            self.assertIn('Не все записи',out)
        self.assertEqual(summary,self.s.summary(self.cid,self.day,'ARS'))

    def test_menu_selection_and_routing(self):
        with patch.object(bot,'STORE',self.s),patch.object(bot,'render',return_value=True):
            self.assertTrue(bot.handle_menu(self.cid,self.cid,ui.OP_STYLE_HOME))
            self.assertEqual(self.s.panel(self.cid)['view_screen'],'operation_style')
            for caption,n in ui.OP_STYLE_BUTTONS.items():
                self.assertTrue(bot._routing_control(caption));self.assertTrue(bot._routing_control('✅ '+caption))
                self.assertTrue(bot.handle_menu(self.cid,self.cid,caption))
                self.assertEqual(self.s.panel(self.cid)['operation_style'],n)
                text,markup=ui.operation_style_view(n)
                self.assertIn('Предпросмотр',text)
                labels=[b['text'] for row in markup['keyboard'] for b in row]
                self.assertIn('✅ '+caption,labels)
            self.s.update_panel(self.cid,view_screen='day')
            bot.handle_menu(self.cid,self.cid,next(iter(ui.OP_STYLE_BUTTONS)))
            self.assertEqual(self.s.panel(self.cid)['operation_style'],0)
            bot.handle_menu(self.cid,self.cid+1,ui.OP_STYLE_HOME)
            self.assertEqual(self.s.panel(self.cid)['view_screen'],'day')

    def test_settings_button(self):
        from types import SimpleNamespace
        for peer in (None,SimpleNamespace()):
            _,markup=ui.settings_view(peer,None)
            self.assertIn(ui.OP_STYLE_HOME,[b['text'] for row in markup['keyboard'] for b in row])

if __name__=='__main__':unittest.main()
