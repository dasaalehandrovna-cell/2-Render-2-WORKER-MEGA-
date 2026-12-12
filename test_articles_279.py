"""Regression tests for the unified article UI and retroactive category rules."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import bot
import ui
from storage import Storage
from finance_parser import Transaction
from test_bot_271 import FakeTG

DAY='2026-11-24'
CID=120031

class Article279(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        self.s=Storage(Path(tmp.name))
        self.s.update_panel(CID,view_date=DAY,currency='ARS',view_screen='day')
    def add(self,key,note,amount=-100,currency='ARS',cid=CID):
        self.s.add_transaction(cid,key,DAY,Transaction(amount,currency,note,False),12)
        return self.s.transaction_by_key(cid,key)
    def row(self,key,cid=CID):return self.s.transaction_by_key(cid,key)
    def test_new_rule_retroactive_scope_manual_zero_forward(self):
        a=self.add('old','БЕНЗИН АЗС');manual=self.add('manual','бензин')
        f=self.add('fwd:888:42:120031','бензин');self.add('usd','бензин',currency='USD')
        self.add('income','бензин',amount=100);self.add('zero','бензин',amount=0)
        self.add('else','бензин',cid=1234)
        self.s.assign_category(CID,manual['uid'],'ARS',None)
        before=self.s.summary(CID,DAY,'ARS')
        cat=self.s.save_category_details(CID,'ARS','Автомобиль','бензин')
        self.assertEqual(self.row('old')['category_id'],cat)
        self.assertEqual(self.row('old')['uid'],a['uid'])
        self.assertEqual(self.row('old')['revision'],a['revision']+1)
        self.assertEqual(self.row('fwd:888:42:120031')['category_id'],cat)
        self.assertFalse(self.s.has_forward_overrides(CID,'fwd:888:42:120031'))
        for k in ('manual','usd','income','zero'):self.assertIsNone(self.row(k)['category_id'])
        self.assertIsNone(self.row('else',1234)['category_id'])
        self.assertEqual(self.s.summary(CID,DAY,'ARS')['chat_balance'],before['chat_balance'])
        self.assertTrue(self.s.verify_finance(CID)['ok'])
        self.assertEqual(self.s.reapply_categories(CID,'ARS'),0)
    def test_edit_rules_automatically_reclassifies_and_journals_only_changed_rows(self):
        cat=self.s.save_category_details(CID,'ARS','Еда','хлеб')
        self.add('bread','хлеб');self.add('rice','рис');self.add('manual','хлеб')
        self.s.assign_category(CID,self.row('manual')['uid'],'ARS',cat)
        db=self.s.connect(CID);seq=db.execute('SELECT MAX(id) FROM critical_events').fetchone()[0];db.close()
        self.s.set_keywords(CID,cat,'рис','ARS')
        self.assertIsNone(self.row('bread')['category_id'])
        self.assertEqual(self.row('rice')['category_id'],cat)
        self.assertEqual(self.row('manual')['category_id'],cat)
        db=self.s.connect(CID)
        self.assertEqual(db.execute("SELECT COUNT(*) FROM critical_events WHERE id>? AND table_name='ledger'",(seq,)).fetchone()[0],2)
        db.close()
        # Longer keyword keeps the same precedence as normal new finance input.
        special=self.s.save_category_details(CID,'ARS','Рис длинный','рис длинный')
        self.add('special','рис длинный')
        self.assertEqual(self.row('special')['category_id'],special)
        self.s.save_category_details(CID,'ARS','Еда','рис, хлеб',cat)
        self.assertEqual(self.row('bread')['category_id'],cat)
        self.assertEqual(self.row('special')['category_id'],special)
    def test_keyset_multiple_batches_and_existing_rules(self):
        cat=self.s.save_category_details(CID,'ARS','Тест','тест')
        for i in range(260):self.add('k'+str(i),'тест')
        db=self.s.connect(CID);db.execute('UPDATE ledger SET category_id=NULL');db.close()
        self.assertEqual(self.s.reapply_categories(CID,'ARS'),260)
        self.assertEqual(self.s.reapply_categories(CID,'ARS'),0)
        self.assertEqual(self.s.category_month_stat(CID,cat,DAY[:7],'ARS')['count'],260)
    def test_report_dates_and_combined_buttons(self):
        cat=self.s.save_category_details(CID,'ARS','Автомобиль 2','бензин')
        self.add('a','бензин')
        text,markup=ui.article_report_view(self.s,CID,'2026-11-01',DAY,'ARS',cat=cat)
        self.assertIn('01.11.26 — 24.11.26',text)
        self.assertIn('24.11.26:',text)
        self.assertNotIn('2026-11-',text)
        for label in ('➕ Новая статья','↕️ Порядок статей','✏️ Настроить статью','🔄 Применить статьи','🔎 Фильтр статьи'):
            self.assertIn(label,str(markup))
        _,main,_=ui.dashboard(self.s,CID,DAY,'ARS')
        labels=[b['text'] for row in main['keyboard'] for b in row]
        self.assertEqual(labels.count('📚 Расходы по статьям'),1)
        self.assertNotIn('📁 Статьи',labels)
    def test_actual_menu_filter_lower_keyboard_both_editions(self):
        cat=self.s.save_category_details(CID,'ARS','Автомобиль 2','бензин')
        self.s.save_category_details(CID,'USD','Other','gas')
        tg=FakeTG()
        with patch.object(bot,'STORE',self.s),patch.object(bot,'TG',tg),patch.object(bot,'chat_rules',return_value=None),patch.object(bot,'chat_owner',return_value=CID),patch.object(bot,'restore_menu_action',return_value=False):
            def press(x): self.assertTrue(bot.handle_menu(CID,CID,x,chat_type='private'))
            press('📁 Статьи');self.assertEqual(self.s.panel(CID)['view_screen'],'articles_report')
            press('🔎 Фильтр статьи');self.assertEqual(self.s.panel(CID)['view_screen'],'report_category_picker')
            self.assertIsNone(self.s.state(CID,CID))
            replies=[p['reply_markup'] for m,p in tg.calls if m=='sendMessage' and 'keyboard' in p.get('reply_markup',{})]
            self.assertIn('📁 Фильтр · Автомобиль 2',str(replies[-1]));self.assertNotIn('Other',str(replies[-1]))
            press('📁 Фильтр · Автомобиль 2');self.assertEqual(self.s.panel(CID)['report_category'],cat)
            self.assertEqual(self.s.panel(CID)['view_screen'],'articles_report')
            replies=[p['reply_markup'] for m,p in tg.calls if m=='sendMessage' and 'keyboard' in p.get('reply_markup',{})]
            self.assertNotIn('📁 Фильтр · Автомобиль 2',str(replies[-1]))
            press('✏️ Настроить статью');self.assertEqual(self.s.panel(CID)['category_id'],cat)
            press('⬅️ Все статьи');self.assertEqual(self.s.panel(CID)['view_screen'],'articles_report')
            press('🔎 Фильтр статьи');press('📁 Все расходы');self.assertIsNone(self.s.panel(CID)['report_category'])
            press('📁 Фильтр · Автомобиль 2') # stale lower button is consumed, not finance.
            self.assertIsNone(self.s.panel(CID)['report_category'])
    def test_filter_pagination_and_empty_currency(self):
        for i in range(10):self.s.add_category(CID,f'Article {i}','ARS')
        _,m=ui.article_filter_view(self.s,CID,'ARS',0)
        self.assertIn('Фильтр статей ▶️',str(m));self.assertNotIn('Article 9',str(m))
        _,m=ui.article_filter_view(self.s,CID,'ARS',1)
        self.assertIn('Article 9',str(m));self.assertNotIn('Фильтр статей ▶️',str(m))
        txt,m=ui.article_filter_view(self.s,CID,'USD',999)
        self.assertIn('Статей пока нет',txt);self.assertIn('1/1',txt)

if __name__=='__main__':unittest.main()
