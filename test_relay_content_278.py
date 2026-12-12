"""2.7.8 content-only Telegram forwarding / sender identity regressions."""
import unittest
from unittest.mock import patch, MagicMock
import bot

SRC=-100811

class IncomingRelayContent278(unittest.TestCase):
    def setUp(self):
        self.msg={'chat':{'id':SRC,'type':'supergroup'},'message_id':301,
                  'from':{'id':90,'is_bot':False},'text':'обычное сообщение'}

    def _mock_route(self,msg,txt):
        rules=MagicMock()
        rules.registered.return_value=True
        rules.routes_fast.return_value=[{'dest_chat':-100901,'normal_enabled':1,'finance_enabled':1}]
        engine=MagicMock()
        engine.schedule.return_value=True
        with patch.object(bot,'OWNER_ID',1),patch.object(bot,'system_routes',return_value=rules), \
             patch.object(bot,'chat_engine',return_value=engine), \
             patch.object(bot,'parse_financial_message',return_value=()):
            forwarded=bot.forward_without_finance_owner(msg,txt)
        return forwarded,engine,rules

    def test_bot_message_that_looks_like_command_routes(self):
        msg={**self.msg,'from':{'id':999,'is_bot':True},'text':'/start'}
        forwarded,engine,_=self._mock_route(msg,msg['text'])
        self.assertTrue(forwarded)
        engine.schedule.assert_called_once()

    def test_bot_button_caption_routes(self):
        msg={**self.msg,'from':{'id':999,'is_bot':True},'text':'🔁 Пересылка'}
        self.assertTrue(self._mock_route(msg,msg['text'])[0])

    def test_sender_chat_with_fake_human_routes(self):
        msg={**self.msg,'sender_chat':{'id':-100555,'type':'channel'},'text':'/help'}
        self.assertTrue(self._mock_route(msg,msg['text'])[0])

    def test_user_forwarded_legacy_marker_routes(self):
        for marker in ({'forward_origin':{'type':'user','sender_user':{'id':10}}},
                       {'forward_from_chat':{'id':-100333}},
                       {'forward_sender_name':'Anonymous'},
                       {'via_bot':{'id':888}}):
            with self.subTest(marker=marker):
                msg={**self.msg,**marker,'text':'/calendar'}
                self.assertTrue(self._mock_route(msg,msg['text'])[0])

    def test_plain_user_command_not_routed(self):
        forwarded,engine,_=self._mock_route({**self.msg,'text':'/start'},'/start')
        self.assertFalse(forwarded)
        engine.schedule.assert_not_called()

    def test_route_must_exist(self):
        rules=MagicMock()
        rules.registered.return_value=True
        rules.routes_fast.return_value=[]
        with patch.object(bot,'OWNER_ID',1),patch.object(bot,'system_routes',return_value=rules):
            self.assertFalse(bot.forward_without_finance_owner({**self.msg,'forward_date':1234},'/start'))

    def test_user_forward_bypasses_command_handler(self):
        msg={**self.msg,'text':'/start',
             'forward_origin':{'type':'user','sender_user':{'id':987}}}
        with patch.object(bot,'remember_for_system_owner') as catalog, \
             patch.object(bot,'_forwarded_user_content',return_value=True) as route, \
             patch.object(bot,'open_dashboard') as dashboard:
            bot.handle_message(msg)
        catalog.assert_called_once()
        route.assert_called_once_with(msg,90,'supergroup')
        dashboard.assert_not_called()

    def test_sender_chat_bypasses_manager_ui_even_with_from_user(self):
        msg={**self.msg,'text':'/start','sender_chat':{'id':-100222}}
        with patch.object(bot,'forward_without_finance_owner',return_value=True) as fwd, \
             patch.object(bot,'open_dashboard') as dashboard:
            bot.handle_message(msg)
        fwd.assert_called_once_with(msg,'/start')
        dashboard.assert_not_called()

    def test_forwarded_finance_persists_only_when_authorized(self):
        msg={**self.msg,'text':'10 оплата','forward_date':1234}
        rules=MagicMock()
        rules.registered.return_value=True
        rules.finance_mode.return_value='silent'
        with patch.object(bot,'forward_without_finance_owner',return_value=True), \
             patch.object(bot,'_user_can_process',return_value=True), \
             patch.object(bot,'chat_rules',return_value=rules), \
             patch.object(bot,'can_manage',return_value=True), \
             patch.object(bot,'parse_message_finance',return_value=('tx',)), \
             patch.object(bot,'finance_day',return_value='2026-11-24'), \
             patch.object(bot,'store_message_finance',return_value=1) as saved, \
             patch.object(bot,'MEGA') as mega:
            self.assertTrue(bot._forwarded_user_content(msg,90,'supergroup'))
        saved.assert_called_once_with(SRC,f'tg:{SRC}:301','2026-11-24',('tx',),301)
        mega.mark_dirty.assert_called_once()

    def test_local_finance_commit_precedes_relay(self):
        msg={**self.msg,'text':'10 расход','forward_date':1234}
        rules=MagicMock()
        rules.registered.return_value=True
        rules.finance_mode.return_value='silent'
        order=[]
        def save(*args,**kwargs):
            order.append('sqlite_commit')
            return 1
        def route(*args,**kwargs):
            order.append('route_schedule')
            return True
        with patch.object(bot,'forward_without_finance_owner',side_effect=route), \
             patch.object(bot,'_user_can_process',return_value=True), \
             patch.object(bot,'chat_rules',return_value=rules), \
             patch.object(bot,'can_manage',return_value=True), \
             patch.object(bot,'parse_message_finance',return_value=('tx',)), \
             patch.object(bot,'finance_day',return_value='2026-11-24'), \
             patch.object(bot,'store_message_finance',side_effect=save), \
             patch.object(bot,'MEGA'):
            self.assertTrue(bot._forwarded_user_content(msg,90,'supergroup'))
        self.assertEqual(order,['sqlite_commit','route_schedule'])

    def test_forwarded_finance_not_saved_by_nonmanager(self):
        msg={**self.msg,'text':'10 оплата','forward_date':1234}
        rules=MagicMock()
        rules.registered.return_value=True
        rules.finance_mode.return_value='visible'
        with patch.object(bot,'forward_without_finance_owner',return_value=True), \
             patch.object(bot,'_user_can_process',return_value=True), \
             patch.object(bot,'chat_rules',return_value=rules), \
             patch.object(bot,'can_manage',return_value=False), \
             patch.object(bot,'ALLOW_GROUP_FINANCE',False), \
             patch.object(bot,'store_message_finance') as saved:
            self.assertTrue(bot._forwarded_user_content(msg,90,'supergroup'))
        saved.assert_not_called()

    def test_channel_message_without_user_is_forwarded(self):
        msg={'chat':{'id':-100123,'type':'channel'},'message_id':301,'text':'📤 передача'}
        with patch.object(bot,'forward_without_finance_owner',return_value=True) as fwd:
            bot.handle_message(msg)
        fwd.assert_called_once_with(msg,'📤 передача')

if __name__=='__main__':unittest.main()
