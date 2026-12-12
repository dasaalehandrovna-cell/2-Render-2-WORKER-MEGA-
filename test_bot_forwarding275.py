"""2.7.5 edge-case tests: Telegram automation senders and boot write gate."""
import unittest
from unittest.mock import patch
import bot

class BotDelivery275(unittest.TestCase):
    def test_message_sent_by_another_bot_is_forwarded_not_controller(self):
        msg={'chat':{'id':-100123,'type':'supergroup'},'message_id':16,
             'from':{'id':999,'is_bot':True},'text':'бот 10'}
        with patch.object(bot,'forward_without_finance_owner',return_value=True) as routed, \
             patch.object(bot,'remember_for_system_owner') as register:
            bot.handle_message(msg)
            routed.assert_called_once_with(msg,'бот 10')
            register.assert_not_called()

    def test_anonymous_sender_chat_eligible_for_existing_route(self):
        msg={'chat':{'id':-100123,'type':'supergroup'},'message_id':17,
             'sender_chat':{'id':-100123,'type':'supergroup'},'caption':'канал 15'}
        with patch.object(bot,'forward_without_finance_owner',return_value=True) as routed:
            bot.handle_message(msg)
            routed.assert_called_once_with(msg,'канал 15')

    def test_channel_post_is_sent_to_content_handler(self):
        msg={'chat':{'id':-100456,'type':'channel'},'message_id':18,'text':'привет'}
        with patch.object(bot,'handle_message') as handler:
            bot.handle_update({'update_id':1234,'channel_post':msg})
            handler.assert_called_once_with(msg)

    def test_webhook_returns_retryable_503_before_restored(self):
        class FakeHandler:
            path='/webhook'
            headers={'X-Telegram-Bot-Api-Secret-Token':'secret'}
            def __init__(self):self.status=None
            def send_response(self,status):self.status=status
            def send_header(self,*args):pass
            def end_headers(self):pass
        obj=FakeHandler()
        with patch.object(bot,'WEBHOOK_SECRET','secret'):
            bot.BOOT_READY.clear()
            bot.Handler.do_POST(obj)
        self.assertEqual(obj.status,503)

if __name__=='__main__':unittest.main()
