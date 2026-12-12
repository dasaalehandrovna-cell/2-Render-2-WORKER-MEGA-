"""FAST engine regression: actual async HTTP, direct routing and parallel UI generations."""
import asyncio
import threading
import unittest
from unittest.mock import patch
from aiohttp import ClientSession, web
import bot,fast_engine,ui
from test_panel_2722 import EditFirst


class FastPanel(EditFirst):
    def test_fast_day_uses_one_render_snapshot_and_no_mapping_lookup(self):
        c=self.cid
        self.store.set_interface(c,'interface_mode','inline')
        self.store.update_panel(c,view_date='2026-12-04',view_screen='day')
        mid=bot.render(c)
        cb={'id':'cb','from':{'id':c},'message':{'chat':{'id':c,'type':'private'},'message_id':mid},'data':'n:prev'}
        with patch.object(self.store,'panel',wraps=self.store.panel) as panel,patch.object(self.store,'interface_action',wraps=self.store.interface_action) as lookup,patch.object(bot,'handle_menu') as legacy:
            bot.handle_callback(cb)
            self.assertEqual(panel.call_count,2) # callback validation + render snapshot
            lookup.assert_not_called();legacy.assert_not_called()
        self.assertEqual(self.store.panel(c)['view_date'],'2026-12-03')
        self.assertEqual(self.store.panel(c)['message_id'],mid)
    def test_month_renderer_uses_snapshot(self):
        self.store.update_panel(self.cid,view_screen='month',view_date='2026-12-04',currency='ARS')
        mid=bot.render(self.cid)
        self.assertIn('Месяц',self.tg.messages[self.cid,mid]['text'])
    def test_atomic_shift_no_lost_updates(self):
        self.store.update_panel(self.cid,view_date='2026-12-04',view_screen='day')
        threads=[threading.Thread(target=self.store.shift_panel_day,args=(self.cid,'2026-12-04',-1)) for _ in range(10)]
        for t in threads:t.start()
        for t in threads:t.join()
        self.assertEqual(self.store.panel(self.cid)['view_date'],'2026-11-24')
    def test_legacy_mapped_button_still_works(self):
        self.store.set_interface(self.cid,'interface_mode','inline')
        mid=self.write(markup=ui.keyboard([['A']]))
        import reminder_bridge as rem
        cb={'id':'cb','from':{'id':self.cid},'message':{'chat':{'id':self.cid,'type':'private'},'message_id':mid},'data':'u:'+rem.button_key('A')}
        with patch.object(bot,'handle_menu') as route:bot.handle_callback(cb);route.assert_called_once()
    def test_unshown_direct_button_does_not_navigate(self):
        self.store.set_interface(self.cid,'interface_mode','inline')
        mid=self.write(markup=ui.keyboard([['🏠 Сегодня']]))
        cb={'id':'cb','from':{'id':self.cid},'message':{'chat':{'id':self.cid,'type':'private'},'message_id':mid},'data':'n:calendar'}
        with patch.object(bot,'set_screen') as route:bot.handle_callback(cb);route.assert_not_called()


class AsyncTransport(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.connections=[];self.ack_started=asyncio.Event();self.ack_release=asyncio.Event();self.edit_done=asyncio.Event()
        async def api(request):
            self.connections.append(request.transport)
            method=request.match_info['method']
            await request.json()
            if method=='answerCallbackQuery':
                self.ack_started.set();await self.ack_release.wait()
            if method=='editMessageText':self.edit_done.set()
            return web.json_response({'ok':True,'result':True})
        app=web.Application();app.router.add_post('/{method}',api)
        self.runner=web.AppRunner(app);await self.runner.setup()
        site=web.TCPSite(self.runner,'127.0.0.1',0);await site.start()
        self.session=ClientSession();self.addAsyncCleanup(self.session.close);self.addAsyncCleanup(self.runner.cleanup)
        self.t=bot.Telegram('not-a-token');self.t.base=f'http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}/'
        self.t.transport=fast_engine.Transport(asyncio.get_running_loop(),self.session)
    async def test_persistent_session(self):
        for _ in range(3):self.assertTrue(await asyncio.to_thread(self.t.call,'getMe',{}))
        self.assertTrue(all(c is self.connections[0] for c in self.connections))
    async def test_ack_does_not_block_edit(self):
        try:
            self.assertTrue(await asyncio.to_thread(self.t.defer,'answerCallbackQuery',{'callback_query_id':'x'}))
            await asyncio.wait_for(self.ack_started.wait(),1)
            self.assertTrue(await asyncio.wait_for(asyncio.to_thread(self.t.call,'editMessageText',{}),1))
            self.assertTrue(self.edit_done.is_set());self.assertFalse(self.ack_release.is_set())
        finally:self.ack_release.set()


class AsyncIngress(unittest.IsolatedAsyncioTestCase):
    async def test_real_webhook_validation_and_no_early_ack(self):
        import socket
        with socket.socket() as sock:
            sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
        ready=asyncio.Event();boot=threading.Event();entered=threading.Event();release=threading.Event()
        def receive(update):
            entered.set();self.assertTrue(release.wait(3))
        with patch.object(bot,'PORT',port),patch.object(bot,'WEBHOOK_SECRET','test-secret'),patch.object(bot,'BOOT_READY',boot),patch.object(bot,'TG',bot.Telegram('not-a-token')),patch.object(bot,'handle_update',side_effect=receive),patch.object(bot,'_boot_diagnostic',return_value=False):
            task=asyncio.create_task(fast_engine.serve(bot,ready.set))
            try:
                await asyncio.wait_for(ready.wait(),2)
                base=f'http://127.0.0.1:{port}'
                async with ClientSession() as client:
                    async with client.get(base+'/health') as res:
                        self.assertEqual(res.status,200);self.assertEqual((await res.json())['version'],'2.7.77')
                    async with client.head(base+'/health') as res:self.assertEqual(res.status,200)
                    async with client.post(base+'/webhook',json={'update_id':1}) as res:self.assertEqual(res.status,403)
                    headers={'X-Telegram-Bot-Api-Secret-Token':'test-secret'}
                    async with client.post(base+'/webhook',headers=headers,json={'update_id':1}) as res:self.assertEqual(res.status,503)
                    boot.set()
                    async def send():
                        async with client.post(base+'/webhook',headers=headers,json={'update_id':1}) as res:
                            return res.status,await res.read()
                    request=asyncio.create_task(send())
                    self.assertTrue(await asyncio.to_thread(entered.wait,2));self.assertFalse(request.done())
                    release.set();self.assertEqual(await request,(200,b'OK'))
            finally:
                release.set();task.cancel()
                with self.assertRaises(asyncio.CancelledError):await task

if __name__=='__main__':unittest.main()
