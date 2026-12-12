"""2.7.7: destination-local finance edits, deletes, UI and MEGA critical recovery."""
import gzip
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import bot
import ui
from finance_parser import Transaction
from storage import Storage
from critical_recovery import replay_one

DAY='2026-11-24'
SRC=1001
DST=2002
MID=88
KEY=f'fwd:{SRC}:{MID}:{DST}'
ORIG=f'tg:{SRC}:{MID}'

class ForwardLocal277(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store=Storage(Path(self.tmp.name)/'data')
        self.tx=Transaction(-12300,'ARS','аренда',False)
        self.store.add_transaction(SRC,ORIG,DAY,self.tx,MID)
        self.store.add_transaction(DST,KEY,DAY,self.tx,1200,
                                   origin_chat_id=SRC,origin_uid=self.store.message_transactions(SRC,ORIG)[0]['uid'])
        self.ledger=self.store.transaction_by_key(DST,KEY)

    def test_forward_visible_in_buttons_and_bulk_selection(self):
        text,buttons=ui.operations_view(self.store,DST,DAY,'ARS')
        labels=str(buttons)
        self.assertIn('✏️',labels)
        self.assertIn('🗑',labels)
        self.assertTrue(self.store.toggle_bulk_uid(DST,DST,self.ledger['uid'],'ARS'))
        text,buttons=ui.operations_view(self.store,DST,DAY,'ARS',selected=self.store.bulk_candidates(DST,DST))
        self.assertIn('✅🗑',str(buttons))
        self.assertIn('🗑 Выбранные (1)',str(buttons))
        self.assertFalse(self.store.toggle_bulk_uid(DST,DST,self.ledger['uid'],'ARS'))
        self.assertNotIn('🗑 Выбранные (1)',str(ui.operations_view(self.store,DST,DAY,'ARS')[1]))

    def test_edit_template_created_from_forward(self):
        draft=ui.record_edit_draft(self.ledger)
        self.assertIn('✏️UID:',draft)
        self.assertIn(self.ledger['uid'],draft)
        self.assertIn('✏️ Изменить запись',str(ui.record_edit_view(self.ledger)[1]))
        messages=[]
        with patch.object(bot,'STORE',self.store),patch.object(bot,'safe_call',side_effect=lambda method,opts:messages.append((method,opts))),patch.object(bot,'render',return_value=None):
            self.store.update_panel(DST,view_date=DAY,currency='ARS',view_screen='operations')
            bot._send_edit_template(DST,self.ledger,user_id=DST)
        self.assertEqual(messages[0][0],'sendMessage')
        self.assertEqual(messages[0][1]['reply_markup']['inline_keyboard'][0][0]['text'],'✏️ Вставить в поле')

    def test_edit_destination_only_and_protect_later_source_change(self):
        new=Transaction(-25000,'ARS','исправлено',False)
        with patch.object(bot,'STORE',self.store),patch.object(bot,'MEGA') as mega:
            result=bot._finance_change(DST,self.ledger,new,expected_revision=1)
        self.assertTrue(result)
        mega.mark_dirty.assert_called_once()
        self.assertEqual(self.store.message_transactions(SRC,ORIG)[0]['note'],'аренда')
        self.assertEqual(self.store.transaction_by_key(DST,KEY)['note'],'исправлено')
        self.assertTrue(self.store.has_forward_overrides(DST,KEY))
        modified=self.store.replace_message_transactions(DST,KEY,[Transaction(-30000,'ARS','новый источник',False)],
                              day=DAY,message_id=1200,origin_chat_id=SRC)
        self.assertEqual(modified,0)
        self.assertEqual(self.store.transaction_by_key(DST,KEY)['amount_minor'],-25000)
        self.assertTrue(self.store.verify_finance(DST)['ok'])

    def test_single_delete_is_not_resurrected_and_source_remains(self):
        with patch.object(bot,'STORE',self.store),patch.object(bot,'MEGA'):
            self.assertTrue(bot._finance_change(DST,self.ledger,delete=True,expected_revision=1))
        self.assertIsNone(self.store.transaction_by_key(DST,KEY))
        self.assertIsNotNone(self.store.transaction_by_key(SRC,ORIG))
        self.assertEqual(self.store.replace_message_transactions(DST,KEY,[self.tx],
            day=DAY,message_id=1200,origin_chat_id=SRC),0)
        self.assertEqual(self.store.add_transaction(DST,KEY,DAY,self.tx,1200)[0],False)
        self.assertEqual(self.store.summary(DST,DAY,'ARS')['expense'],0)
        self.assertTrue(self.store.verify_finance(DST)['ok'])

    def test_bulk_delete_mixed_source_and_forward(self):
        self.store.add_transaction(DST,f'tg:{DST}:11',DAY,Transaction(70000,'ARS','доход',False),11)
        self.store.toggle_bulk_uid(DST,DST,self.ledger['uid'],'ARS')
        own=self.store.transaction_by_key(DST,f'tg:{DST}:11')
        self.store.toggle_bulk_uid(DST,DST,own['uid'],'ARS')
        ids=self.store.bulk_candidates(DST,DST)
        deleted=self.store.bulk_delete(DST,ids,expected=self.store.bulk_snapshot(DST,DST))
        self.assertEqual(len(deleted),2)
        self.assertTrue(self.store.has_forward_overrides(DST,KEY))
        self.assertEqual(self.store.summary(DST,DAY,'ARS')['chat_balance'],0)
        self.assertTrue(self.store.verify_finance(DST)['ok'])
        self.assertIsNotNone(self.store.transaction_by_key(SRC,ORIG))

    def test_category_assignment_on_forward_is_local(self):
        category=self.store.save_category_details(DST,'ARS','Проживание','аренда')
        self.assertTrue(self.store.assign_category(DST,self.ledger['uid'],'ARS',category))
        self.assertTrue(self.store.has_forward_overrides(DST,KEY))
        before=self.store.transaction_by_key(DST,KEY)
        self.store.replace_message_transactions(DST,KEY,[Transaction(-50000,'ARS','другая',False)],
                                   day=DAY,message_id=1200,origin_chat_id=SRC)
        after=self.store.transaction_by_key(DST,KEY)
        self.assertEqual(after['category_id'],category)
        self.assertEqual(after['amount_minor'],before['amount_minor'])

    def test_real_menu_edit_and_delete_buttons(self):
        rows,_=self.store.entries(DST,DAY,'ARS')
        _rec,edit_caption,delete_caption=ui.operation_caption_rows(rows)[0]
        self.store.update_panel(DST,view_screen='operations',view_date=DAY,currency='ARS')
        with patch.object(bot,'STORE',self.store), patch.object(bot,'restore_menu_action',return_value=False), \
             patch.object(bot,'render',return_value=True), \
             patch.object(bot,'_send_edit_template') as insert:
            self.assertTrue(bot.handle_menu(DST,DST,edit_caption,chat_type='private'))
            insert.assert_called_once()
            self.assertEqual(self.store.state(DST,DST)['record_uid'],self.ledger['uid'])
            self.assertTrue(bot.handle_menu(DST,DST,delete_caption,chat_type='private'))
            self.assertEqual(self.store.bulk_candidates(DST,DST),[self.ledger['id']])

    def test_origin_update_without_local_override_still_propagates(self):
        from forwarding_sql import ForwardEngine
        from unittest.mock import Mock
        routes=Mock()
        routes.deliveries.return_value=[dict(dest_chat=DST,dest_message=1200,
            day_key=DAY,finance_enabled=1)]
        tg=Mock()
        engine=ForwardEngine(routes,self.store,tg)
        changed=Transaction(-20100,'ARS','новое у источника',False)
        engine.propagate_finance_change(SRC,MID,[changed],DAY)
        self.assertEqual(self.store.transaction_by_key(DST,KEY)['note'],'новое у источника')
        self.assertEqual(tg.call.call_args.args[0],'editMessageText')
        self.assertTrue(self.store.verify_finance(DST)['ok'])
        self.store.edit_transaction_by_uid(DST,self.ledger['uid'],
            Transaction(-100,'ARS','локальное',False),expected_revision=2)
        tg.reset_mock()
        engine.propagate_finance_change(SRC,MID,[Transaction(-50000,'ARS','снова источник',False)],DAY)
        self.assertEqual(self.store.transaction_by_key(DST,KEY)['note'],'снова источник')
        tg.call.assert_called_once()
        self.assertTrue(self.store.verify_finance(DST)['ok'])

    def test_megacritical_replay_from_legacy_snapshot(self):
        self.store.add_transaction(DST,'other',DAY,Transaction(0,'ARS','zero',False),12)
        sourcefile=self.store._file(DST)
        base=Path(self.tmp.name)/'legacy_snapshot.sqlite3'
        with sqlite3.connect(base) as dst,sqlite3.connect(sourcefile) as src:
            src.backup(dst)
            # Simulate actual v2.7.6 before the new overrides table existed.
            dst.execute('DROP TABLE forward_local_overrides')
        orig_events=[]
        with sqlite3.connect(base) as db:
            checkpoint=db.execute('SELECT COALESCE(MAX(id),0) FROM critical_events').fetchone()[0]
        rec=self.store.transaction_by_key(DST,KEY)
        self.store.delete_transaction_by_uid(DST,rec['uid'],expected_revision=1)
        with sqlite3.connect(sourcefile) as db:
            for seq,table,action,k,r,utc in db.execute(
                'SELECT id,table_name,action,key_json,row_json,recorded_at FROM critical_events WHERE id>? ORDER BY id',
                (checkpoint,)):
                orig_events.append({'seq':seq,'table':table,'action':action,
                                    'key':json.loads(k),'row':json.loads(r),'utc':utc})
        self.assertEqual([e['table'] for e in orig_events],['forward_local_overrides','ledger'])
        tail=Path(self.tmp.name)/'tail.json.gz'
        with gzip.open(tail,'wt',encoding='utf-8') as f:
            json.dump({'kind':'pereprava_critical_cumulative_v2','chat_id':DST,
                       'module':'finance','events':orig_events},f)
        applied=replay_one(base,'finance',[tail])
        self.assertEqual(applied,2)
        with sqlite3.connect(base) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM ledger WHERE event_key=?',(KEY,)).fetchone()[0],0)
            self.assertEqual(db.execute('SELECT action FROM forward_local_overrides WHERE event_key=?',(KEY,)).fetchone()[0],'delete')
            self.assertEqual(db.execute('PRAGMA integrity_check').fetchone()[0],'ok')

if __name__=='__main__':unittest.main()
