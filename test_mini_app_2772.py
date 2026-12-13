import unittest,tempfile,time
from types import SimpleNamespace
from unittest.mock import Mock,patch
from storage import Storage
from finance_parser import Transaction
import mini_app

class FullApp(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup);self.s=Storage(tmp.name);self.u=1234
        self.rules=SimpleNamespace(account_started=lambda:True,known_chats=lambda:[],finance_mode=lambda cid:'visible')
        self.mega=Mock();self.links=Mock()
        self.bot=SimpleNamespace(STORE=self.s,BOT_TOKEN='test-only',OWNER_ID=0,RESTORE_BUSY=set(),today=lambda:'2026-12-07',tenant_rules=lambda uid:self.rules,chat_rules=lambda cid:self.rules,can_manage=lambda *a:False,MEGA=self.mega,_sync_bulk_finance=self.links,_finance_change=lambda cid,rec,tx,**kw:self.s.edit_transaction_by_uid(cid,rec['uid'],tx,day=kw['new_day'],expected_revision=kw['expected_revision']))
        self.s.add_transaction(self.u,'test','2026-12-07',Transaction(-100,'ARS','food',False),1)
    def api(self,action,**kw):
        cid=kw.get('chat',self.u)
        if action in mini_app.FORM_KINDS and 'form_ticket' not in kw:
            f=mini_app.form_begin(self.bot,self.u,cid,mini_app.FORM_KINDS[action]);kw.update(form_ticket=f['form_ticket'],form_expires=f['expires'])
        return mini_app.data(self.bot,self.u,{'action':action,'currency':'ARS','day':'2026-12-07',**kw})
    def row(self):return self.api('day')['rows'][0]
    def test_create_idempotent_edit_revision(self):
        for _ in range(2):self.api('create',amount='500',note='new',request_id='a'*32)
        self.assertEqual(self.api('day')['count'],2);r=self.row();self.api('edit',uid=r['uid'],revision=r['revision'],amount='600',note='corrected')
        with self.assertRaises(ValueError):self.api('edit',uid=r['uid'],revision=r['revision'],amount='700',note='stale')
        self.assertEqual(self.api('day')['summary']['chat_balance'],'500')
    def test_delete_requires_ticket_and_revision(self):
        r=self.row();entries=[{'uid':r['uid'],'revision':r['revision']}]
        p=self.api('delete_preview',entries=entries)
        with self.assertRaises(ValueError):self.api('delete',entries=entries,ticket='fake',expires=p['expires'])
        with patch('mini_app.time.time',return_value=p['expires']+1):
            with self.assertRaises(ValueError):self.api('delete',entries=entries,ticket=p['ticket'],expires=p['expires'])
        self.api('delete',entries=entries,ticket=p['ticket'],expires=p['expires']);self.assertEqual(self.api('day')['count'],0);self.links.assert_called_once()
    def test_delete_stale_selection(self):
        r=self.row();entries=[{'uid':r['uid'],'revision':r['revision']}];p=self.api('delete_preview',entries=entries)
        self.api('edit',uid=r['uid'],revision=r['revision'],amount='200',note='edit')
        with self.assertRaises(ValueError):self.api('delete',entries=entries,ticket=p['ticket'],expires=p['expires'])
        self.assertEqual(self.api('day')['count'],1)
    def test_category_and_reserve(self):
        self.api('category_save',name='Food',keywords='food');r=self.row();cat=self.api('articles')['categories'][0]['id'];self.assertEqual(r['category'],'Food')
        self.api('assign',uid=r['uid'],revision=r['revision'],category=0);self.assertEqual(self.row()['category'],'Без статьи')
        self.assertEqual(self.api('articles',category=0)['total'],'100');self.assertEqual(self.api('month')['summary']['expense'],'100')
        self.api('reserve_save',amount='200',note='reserve');self.api('reserve_enabled',enabled=True);r=self.api('reserve');self.assertEqual(r['target'],'200');self.api('reserve_delete',id=r['entries'][0]['id']);self.assertEqual(self.api('reserve')['target'],'0')
    def test_settings_scope(self):
        self.api('timer',key='edit',seconds=42);self.api('preference',key='spiritual_words',enabled=False)
        for mode in ('mini','lower','inline'):
            with self.assertRaises(ValueError):self.api('mode',mode=mode)
        self.assertEqual(self.s.timers(self.u)['edit'],42);self.assertFalse(self.api('settings')['prefs']['spiritual_words']);self.assertEqual(self.api('settings')['mode'],'mini')
        for action in ('create','edit','delete','timer','forward','settings','reserve_save'):
            with self.assertRaises(PermissionError):self.api(action,chat=4321)
        self.bot.RESTORE_BUSY.add(self.u)
        with self.assertRaises(RuntimeError):self.api('timer',key='edit',seconds=50)
    def test_routed_create_does_not_silently_drop_copies(self):
        from forwarding_sql import ForwardStore
        rules=ForwardStore(self.s.root,self.u);rules.set_route(self.u,4321,'finance',True)
        self.bot.OWNER_ID=1;self.bot.system_routes=lambda:rules;self.bot.chat_rules=lambda cid:rules;self.bot.chat_engine=lambda cid:SimpleNamespace(schedule=Mock());self.bot.TG=SimpleNamespace(call=Mock(return_value={'message_id':321}))
        for _ in range(2):self.api('create',amount='500',note='test',request_id='b'*32)
        self.bot.TG.call.assert_called_once();self.assertEqual(self.api('day')['count'],2);self.assertEqual(self.s.transaction_by_key(self.u,f'tg:{self.u}:321')['source_message_id'],321)
    def test_export_and_owner_authorization(self):
        self.bot.export_business_archive=Mock(return_value=True);self.api('export');self.bot.export_business_archive.assert_called_once_with(self.u,self.u)
        self.bot.forwarding_owner=lambda uid:False
        for action in ('forward','forward_set','memory'):
            with self.assertRaises(PermissionError):self.api(action)
    def test_forward_registered_scope(self):
        self.bot.forwarding_owner=lambda uid:True
        rules=SimpleNamespace(registered=lambda cid:cid in (1234,5678),known_chats=lambda:[{'chat_id':1234,'title':'A'},{'chat_id':5678,'title':'B'}],get_route=lambda *a:{'normal_enabled':0,'finance_enabled':1},get_setting=lambda cid,key,default:default,set_route=Mock());self.bot.system_routes=lambda:rules
        self.assertEqual(self.api('forward',source='1234',target='5678')['route']['finance_enabled'],1)
        self.api('forward_set',source='1234',target='5678',kind='finance',enabled=False);rules.set_route.assert_called_once_with(1234,5678,'finance',False)
        with self.assertRaises(ValueError):self.api('forward_set',source='1234',target='999',kind='finance',enabled=True)
if __name__=='__main__':unittest.main()
