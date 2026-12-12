import unittest
from unittest.mock import patch
import bot,ui,reminder_bridge as rem,forwarding_handlers as fh
from test_interface_2751 import Interface

def labels(markup,key):return [b['text'] for row in (markup or {}).get(key,[]) for b in row]
class Command(Interface):
    def test_partition_and_native_picker(self):
        k=ui.keyboard([['🏠 Сегодня','📊 Месяц'],['◀️ День','День ▶️'],['🏠 Сегодня','🔄 Обновить лист (2)']]);k['keyboard'].append([{'text':'📲 Выбрать группу','request_chat':{'request_id':2655,'chat_is_channel':False}}])
        dock,upper,actions=rem.layout(k,'hybrid');a=labels(dock,'keyboard');b=labels(upper,'inline_keyboard')
        self.assertEqual(a,['🏠 Сегодня','📊 Месяц','📲 Выбрать группу']);self.assertEqual(b,['◀️ День','День ▶️','🔄 Обновить лист (2)']);self.assertFalse(set(a)&set(b))
        self.assertEqual(actions[rem.button_key('🔄 Обновить лист (2)')],'nav:🔄 Обновить лист (2)')
        self.assertEqual(dock['keyboard'][-1][0]['request_chat']['request_id'],2655)
    def test_remote_partition(self):
        k={'inline_keyboard':[[{'text':'Добавить','callback_data':'rem:add'},{'text':'Назад','callback_data':'rem:list'}],[{'text':'Текст','callback_data':'rem:field:key:text'}],[{'text':'Завершённые (1)','callback_data':'rem:list:0:1'}]]}
        dock,upper,actions=rem.layout(k,'hybrid',True)
        self.assertEqual(labels(upper,'inline_keyboard'),['Текст']);self.assertEqual(actions[rem.button_key('⏰ ➕ Добавить')],'rem:add')
        self.assertEqual(dock,rem.layout({'inline_keyboard':[[{'text':'Вкл','callback_data':'rem:on:key'}]]},'hybrid',True)[0])
    def test_interface_module_picker_vertical(self):
        for allowed in (True,False):
            _,k=ui.interface_view({'view_screen':'interface'},allow_forward=allowed)
            expected=[label for label,module in ui.INTERFACE_MODULES.items() if allowed or module!='forward']
            expected.append('⬅️ Настройки')
            self.assertEqual([[b['text'] for b in row] for row in k['keyboard']],[[label] for label in expected])
            for mode in ('lower','hybrid','inline'):
                dock,upper,_=rem.layout(k,mode)
                rows=(dock or {}).get('keyboard',[])+(upper or {}).get('inline_keyboard',[])
                self.assertTrue(all(len(row)==1 for row in rows))
                self.assertEqual(set(b['text'] for row in rows for b in row),set(expected))
    def test_grouped_interface(self):
        self.s.update_panel(self.c,view_screen='interface_module');_,k=ui.interface_view(self.s.panel(self.c));self.assertEqual([len(x) for x in k['keyboard'][:3]],[3,2,3])
    def test_secondary_owner_shared_scope_and_revocation(self):
        c=self.c;other=c+1;bad=c+2
        with patch.object(bot,'OWNER_ID',c),patch.object(bot.MEGA,'mark_dirty'):
            self.assertFalse(bot.forwarding_owner(other));self.assertTrue(fh.handle_forward_menu(bot,c,c,'👤 Доп. владелец'))
            self.assertTrue(fh.handle_forward_menu(bot,c,c,str(other)));self.assertTrue(bot.forwarding_owner(other));self.assertFalse(bot.forwarding_owner(bad))
            self.assertTrue(fh.handle_forward_menu(bot,other,other,'/forward'));self.assertEqual(self.s.panel(other)['view_screen'],'forward_home')
            self.assertTrue(fh.handle_forward_menu(bot,other,other,'👤 Доп. владелец'));self.assertEqual(self.s.panel(other)['view_screen'],'forward_owner')
            self.assertFalse(fh.handle_forward_menu(bot,bad,bad,'/forward'));self.assertFalse(fh.handle_forward_menu(bot,-100,other,'/forward'))
            rules=bot.system_routes();self.assertEqual(rules.owner_id,c);self.assertNotEqual(bot.tenant_rules(other).owner_id,c)
            with rules.connection(c) as d:self.assertTrue(d.execute("SELECT 1 FROM critical_events WHERE table_name='settings' AND key_json LIKE '%additional_owner_id%'").fetchone())
            self.assertTrue(fh.handle_forward_menu(bot,c,c,'🗑 Отключить доп. владельца'));self.assertFalse(bot.forwarding_owner(other));self.assertFalse(fh.handle_forward_menu(bot,other,other,'/forward'))
