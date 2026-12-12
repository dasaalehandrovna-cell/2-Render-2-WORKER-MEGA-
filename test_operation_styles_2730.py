import tempfile
import sqlite3
import unittest
from unittest.mock import patch
from xml.etree import ElementTree as ET
import bot
import ui
from storage import Storage
from finance_parser import Transaction


def plain(line):
    return ''.join(ET.fromstring('<root>'+line+'</root>').itertext()).rstrip('\n')


class CompactLine2730(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        self.s=Storage(tmp.name);self.cid=87621

    def test_actual_examples(self):
        rows=[dict(month_number=i,amount_minor=a*100,note=n,category_name=c) for i,a,n,c in [(215,0,': ост; 19.100+300.000',''),(214,-760000,'холодильник',''),(213,-103000,'дизель в Рено','Авто'),(212,-18000,'стройка стяжки 4 уп','Стройка'),(198,3173000,'по курсу 1670',''),(197,-13000,'хлеб продукты','Продукты')]]
        default=list(ui.operation_lines(rows,4,True));old=list(ui.operation_lines(rows,4,True,40))
        for r,new,prev in zip(rows,default,old):
            text=plain(new)
            self.assertLessEqual(ui._display_width(text),28)
            self.assertIn('#'+str(r['month_number']),text)
            self.assertIn(ui.fmt(abs(r['amount_minor'])).replace(' ','.'),text)
            self.assertNotIn('\n',text)
            self.assertLessEqual(len(text),len(plain(prev)))
        self.assertTrue(plain(default[0]).endswith('…'))
        self.assertTrue(plain(default[3]).endswith('…'))
        self.assertEqual([ET.fromstring('<root>'+l+'</root>').findall('code')[1].text for l in default],['        0','  760.000','  103.000','   18.000','3.173.000','   13.000'])

    def test_width_all_styles_and_no_partial_category(self):
        row=dict(month_number=1,amount_minor=-100,note='хлеб',category_name='Очень длинная статья')
        for style in range(8):
            for w in (24,28,32,36,40):
                text=plain(next(ui.operation_lines([row],style,True,w)))
                self.assertLessEqual(ui._display_width(text),w)
                self.assertIn('хлеб',text)
                if '(' in text:self.assertIn('(Очень длинная статья)',text)
        for style in range(8):
            self.assertEqual(list(ui.operation_lines([row],style,False,20)),list(ui.operation_lines([row],style,False,40)))

    def test_width_menu_and_persistence(self):
        with patch.object(bot,'STORE',self.s),patch.object(bot,'render',return_value=True):
            bot.handle_menu(self.cid,self.cid,ui.OP_STYLE_HOME)
            bot.handle_menu(self.cid,self.cid,ui.OP_SINGLE_OFF)
            for w in (28,24,20,40,36,32):
                self.assertEqual(self.s.panel(self.cid)['operation_line_width'],w)
                cap=f'📏 Ширина строки: {w}'
                self.assertTrue(bot._routing_control(cap))
                text,kb=ui.operation_style_view(4,True,w)
                self.assertIn(cap,[b['text'] for row in kb['keyboard'] for b in row])
                self.assertTrue(bot.handle_menu(self.cid,self.cid,cap))
            bot.handle_menu(self.cid,self.cid,'📏 Ширина строки: 28')
            self.s.switch_currency_panel(self.cid,'USD')
            self.assertEqual(Storage(self.s.root).panel(self.cid)['operation_line_width'],24)
            self.assertEqual(self.s.panel(self.cid+1)['operation_line_width'],28)
            self.assertTrue(bot.handle_menu(self.cid,self.cid,'📏 Ширина строки: 24'))
            self.assertEqual(self.s.panel(self.cid)['operation_line_width'],24)

    def test_migrate_and_dashboard(self):
        self.s.panel(self.cid)
        with sqlite3.connect(self.s._file(self.cid,'ui')) as db:
            # Reproduce the historical schema, before durable UI preferences existed.
            for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type='trigger'").fetchall():
                db.execute('DROP TRIGGER '+name)
            for table in ('ui_preferences','google_manual_cells','critical_events','google_tech_pending','google_tech_control'):
                db.execute('DROP TABLE IF EXISTS '+table)
            db.execute('ALTER TABLE panel DROP COLUMN operation_line_width')
        s=Storage(self.s.root)
        self.assertEqual(s.panel(self.cid)['operation_line_width'],28)
        day='2026-11-26'
        s.add_transaction(self.cid,'t',day,Transaction(-690000,'ARS','хлеб продукты '*10,False),1)
        before=s.summary(self.cid,day,'ARS')
        s.update_panel(self.cid,operation_single_line=1,operation_line_width=24)
        text,_,_=ui.dashboard(s,self.cid,day,'ARS')
        line=next(l for l in text.splitlines() if '|<code>#' in l)
        self.assertLessEqual(ui._display_width(plain(line)),24)
        self.assertEqual(s.summary(self.cid,day,'ARS'),before)
