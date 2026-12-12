import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from xml.etree import ElementTree as ET
import ui
import bot
from storage import Storage
from finance_parser import Transaction


def row(n,amount,note,**extra):
    return dict(month_number=n,amount_minor=amount,note=note,**extra)


def plain(line):
    return ''.join(ET.fromstring('<root>'+line+'</root>').itertext())


class OperationStyles2729(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.s=Storage(self.tmp.name);self.cid=1234567

    def test_legacy_exact(self):
        r=row(199,-1530000,'продукты масло сл мол чай',category_name='Продукты',ambiguous=False)
        self.assertEqual(next(ui.operation_lines([r],0)), '➖ <code>#199</code> 15 300 · продукты масло сл мол чай <i>(Продукты)</i>\n')

    def test_eight_styles_single_line(self):
        rows=[row(198,317300000,'очень длинное описание <&>\n'+ 'еда '*25,category_name='продукты',ambiguous=True),row(199,-97690000,'холодильник'),row(200,-690000,'хлеб')]
        for style in range(8):
            with self.subTest(style=style):
                lines=list(ui.operation_lines(rows,style,True))
                for line,r in zip(lines,rows):
                    visible=plain(line).rstrip('\n')
                    self.assertNotIn('\n',visible)
                    self.assertLessEqual(ui._display_width(visible),ui.OP_LINE_WIDTH)
                    self.assertIn('#'+str(r['month_number']),visible)
                    val=ui.fmt(abs(r['amount_minor']))
                    self.assertIn(val.replace(' ','.') if style>=4 else val,visible)
                self.assertTrue(plain(lines[0]).rstrip().endswith('…'))
                self.assertIn('🔴',plain(lines[0]))
                self.assertTrue(plain(lines[2]).rstrip().endswith('хлеб'))

    def test_style4_exact_numeric_padding(self):
        rows=[row(198,317300000,'a'),row(199,-97690000,'b'),row(200,-690000,'c'),row(1,0,'d')]
        for one in (False,True):
            codes=[ET.fromstring('<root>'+line+'</root>').findall('code') for line in ui.operation_lines(rows,4,one)]
            self.assertEqual([c[1].text for c in codes],['3.173.000','  976.900','    6.900','        0'])
            self.assertEqual(len(set(len(c[0].text) for c in codes)),1)
        r=[row(198,317300040,'a'),row(200,-690000,'b')]
        self.assertEqual([ET.fromstring('<root>'+l+'</root>').findall('code')[1].text for l in ui.operation_lines(r,4)],['3.173.000','    6.900'])

    def test_html_escape_and_unicode_width(self):
        r=row(2,-100,'<a> & 🍞食 '*30)
        for style in range(8):
            visible=plain(next(ui.operation_lines([r],style,True))).rstrip()
            self.assertIn('<a> &',visible)
            self.assertLessEqual(ui._display_width(visible),40)
            self.assertTrue(visible.endswith('…'))
        self.assertEqual(ui._short_description('абв',3),'абв')
        self.assertEqual(ui._short_description('🍞🍞🍞',5),'🍞🍞…')

    def test_menu_toggle_and_legacy_routing(self):
        with patch.object(bot,'STORE',self.s),patch.object(bot,'render',return_value=True):
            self.assertTrue(bot.handle_menu(self.cid,self.cid,ui.OP_STYLE_HOME))
            for button in ('Как было','✅ Как было',ui.OP_SINGLE_OFF,ui.OP_SINGLE_ON):
                self.assertTrue(bot._routing_control(button))
            bot.handle_menu(self.cid,self.cid,'Как было')
            bot.handle_menu(self.cid,self.cid,ui.OP_SINGLE_OFF)
            self.assertEqual(self.s.panel(self.cid)['operation_style'],0)
            self.assertEqual(self.s.panel(self.cid)['operation_single_line'],1)
            bot.handle_menu(self.cid,self.cid,next(iter(ui.OP_STYLE_BUTTONS)))
            self.assertEqual(self.s.panel(self.cid)['operation_single_line'],1)
            text,kb=ui.operation_style_view(1,True)
            self.assertIn('…',text)
            self.assertIn(ui.OP_SINGLE_ON,[b['text'] for r in kb['keyboard'] for b in r])
            bot.handle_menu(self.cid,self.cid,ui.OP_SINGLE_ON)
            self.assertEqual(self.s.panel(self.cid)['operation_single_line'],0)
            self.s.update_panel(self.cid,view_screen='day')
            bot.handle_menu(self.cid,self.cid,ui.OP_SINGLE_OFF)
            self.assertEqual(self.s.panel(self.cid)['operation_single_line'],0)

    def test_migration_and_persistence(self):
        self.s.panel(self.cid)
        self.s.update_panel(self.cid,operation_style=7,currency='ARS')
        with sqlite3.connect(self.s._file(self.cid,'ui')) as db:
            # Reproduce the historical schema, before durable UI preferences existed.
            for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type='trigger'").fetchall():
                db.execute('DROP TRIGGER '+name)
            for table in ('ui_preferences','google_manual_cells','critical_events','google_tech_pending','google_tech_control'):
                db.execute('DROP TABLE IF EXISTS '+table)
            db.execute('ALTER TABLE panel DROP COLUMN operation_single_line')
        store=Storage(self.tmp.name)
        self.assertEqual(store.panel(self.cid)['operation_single_line'],0)
        self.assertEqual(store.panel(self.cid)['operation_style'],7)
        store.update_panel(self.cid,operation_single_line=1,operation_style=0)
        store.switch_currency_panel(self.cid,'USD')
        self.assertEqual(Storage(self.tmp.name).panel(self.cid)['operation_single_line'],1)
        self.assertEqual(store.panel(self.cid)['operation_style'],0)
        self.assertEqual(store.panel(self.cid+1)['operation_single_line'],0)

    def test_dashboard_preserves_ledger(self):
        day='2026-11-26';note='хлеб и очень длинное описание '*10
        self.s.add_transaction(self.cid,'x',day,Transaction(-690000,'ARS',note,False),1)
        summary=self.s.summary(self.cid,day,'ARS')
        self.s.update_panel(self.cid,operation_style=3,operation_single_line=1)
        text,_,_=ui.dashboard(self.s,self.cid,day,'ARS')
        self.assertIn('…',text);self.assertNotIn('└',text)
        self.assertEqual(self.s.summary(self.cid,day,'ARS'),summary)
        self.s.update_panel(self.cid,operation_single_line=0)
        text,_,_=ui.dashboard(self.s,self.cid,day,'ARS')
        self.assertIn('└',text)

if __name__=='__main__':unittest.main()
