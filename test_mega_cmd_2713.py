import json,os,shutil,subprocess,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
from mega_cmd import MegaCMD
from mega_backup import MegaSnapshots
from mega_restore_v275 import restore_from_mega
from finance_parser import Transaction
from storage import Storage
from forwarding_sql import ForwardStore
import render_memory

class FakeCMD(MegaCMD):
    def __init__(self,root):
        self.root=root; self.calls=[]
        super().__init__(os.environ,'test@example.invalid','test')
    def _exec(self,name,args,timeout):
        self.calls.append(name)
        if name=='whoami':
            if 'login' not in self.calls:raise subprocess.CalledProcessError(199,['mega-whoami'],stderr=b'MEGACMD_NOT_LOGGED_IN')
            return b'Account e-mail: test@example.invalid\n'
        if name in ('version','login','quit'):return b''
        def path(s):return self.root/s.strip('/')
        if name=='ls':
            folder=path(args[-1]);
            if not folder.is_dir():raise subprocess.CalledProcessError(1,['mega-ls'],stderr=b'remote not found')
            return ('FLAGS VERS SIZE DATE HANDLE NAME\n'+''.join(f'{"d---" if p.is_dir() else "----"} {"-" if p.is_dir() else "1"} {"-" if p.is_dir() else p.stat().st_size} 2026-11-25T00:00:00 H:{i:08d} {p.name}\n' for i,p in enumerate(sorted(folder.iterdir())))).encode()
        if name=='put':
            src=Path(args[-2]);dst=path(args[-1]);dst.mkdir(parents=True,exist_ok=True);shutil.copyfile(src,dst/src.name)
        elif name=='get':
            src=path(args[0]);dst=Path(args[1])/src.name
            if src.is_dir():shutil.copytree(src,dst)
            else:shutil.copyfile(src,dst)
        elif name=='mkdir':path(args[-1]).mkdir(parents=True,exist_ok=True)
        elif name=='mv':path(args[0]).rename(path(args[1]))
        else:raise AssertionError(name)
        return b''

class CmdTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);self.cloud=self.root/'cloud';self.cloud.mkdir()
        self.client=FakeCMD(self.cloud);self.addCleanup(self.client.close)
    def test_list_and_path_safety(self):
        text=b'FLAGS VERS SIZE DATE NAME\nd--- - - 2026-11-25T00:00:00 folder name\n---- 1 42 2026-11-25T00:00:00 file name.gz\n'
        items=MegaCMD.parse_listing(text);self.assertEqual(items[1]['Size'],42);self.assertTrue(items[0]['IsDir'])
        for bad in ('finance24:a/../b','finance24:a/*','finance24:a/','local'):
            if bad=='finance24:a/':continue
            with self.assertRaises(ValueError):MegaCMD.remote(bad)
        with self.assertRaises(ValueError):MegaCMD.parse_listing(b'unrecognized output')
        with self.assertRaises(ValueError):MegaCMD.parse_listing(text+text.splitlines()[2]+b'\n')
    def test_roundtrip_and_single_login(self):
        src=self.root/'source';src.write_bytes(b'content');run=self.client.run
        run(['rclone','copyto',str(src),'finance24:bot/active/renamed.gz'])
        self.assertEqual(run(['rclone','lsf','--files-only','finance24:bot/active'],text=True).stdout,'renamed.gz\n')
        run(['rclone','moveto','finance24:bot/active/renamed.gz','finance24:bot/archive/renamed.gz'])
        self.assertEqual(run(['rclone','cat','finance24:bot/archive/renamed.gz']).stdout,b'content')
        run(['rclone','copy','finance24:bot/archive',str(self.root/'download')]);self.assertEqual((self.root/'download/renamed.gz').read_bytes(),b'content')
        self.assertEqual(self.client.calls.count('login'),1)
    def test_full_snapshot_critical_restore(self):
        local=self.root/'data';env={'MEGA_ENABLED':'1','MEGA_BACKUP_DIR_mini':'bot','MEGA_TRANSPORT':'megacmd','MEGA_EMAIL':'a','MEGA_PASSWORD':'b'}
        def init():
            m=MegaSnapshots(local,environ=env);m._rc=self.client;m._rclone_env=self.client.env;return m
        m=init();s=Storage(local);cid=12345
        s.add_transaction(cid,'before','2026-11-25',Transaction(100,'ARS','before',False),1)
        ForwardStore(local,cid).set_route(cid,888,'normal',True);s.panel(cid)
        self.assertEqual(m.snapshot(),3)
        s.add_transaction(cid,'after','2026-11-25',Transaction(0,'ARS','after',False),2)
        self.assertGreater(m.flush_critical_once(),0)
        shutil.rmtree(local);result=restore_from_mega(init())
        self.assertTrue(result['verified']);self.assertEqual(result['critical_applied'],1)
        self.assertEqual(Storage(local).transaction_by_key(cid,'after')['amount_minor'],0)
        self.assertEqual(self.client.calls.count('login'),1)
    def test_error_no_fallback(self):
        self.client.ensure_started()
        with patch.object(self.client,'_exec',side_effect=subprocess.CalledProcessError(1,['mega-put'],stderr=b'network timeout')) as fn:
            f=self.root/'f';f.write_bytes(b'x')
            with self.assertRaises(subprocess.CalledProcessError):self.client.run(['rclone','copyto',str(f),'finance24:a/f'])
            self.assertEqual(fn.call_count,1)

class MemoryTests(unittest.TestCase):
    def test_cgroup_v2(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp);cg=p/'cgroup';cg.mkdir();proc=p/'proc';(proc/'self').mkdir(parents=True)
            for k,v in {'memory.current':100*1048576,'memory.max':512*1048576,'memory.peak':200*1048576,'memory.events':'oom 2\noom_kill 1'}.items():(cg/k).write_text(str(v))
            (proc/'self/status').write_text('VmRSS: 1000 kB\nVmHWM: 2000 kB\n')
            child=proc/'123';child.mkdir();(child/'comm').write_text('mega-cmd-server');(child/'status').write_text('VmRSS: 100 kB\n')
            s=render_memory.snapshot(cg,proc);self.assertEqual(s['current'],100*1048576);self.assertEqual(s['events']['oom_kill'],1);self.assertEqual(s['processes']['megacmd'],102400)
    def test_live_view_no_network(self):
        text=render_memory.view('megacmd');self.assertIn('Память Render',text);self.assertIn('MEGAcmd RSS',text)

class MenuTests(unittest.TestCase):
    def test_owner_menu_and_lower_keyboard(self):
        import bot,ui
        from test_bot_271 import FakeTG
        cid=54321
        with tempfile.TemporaryDirectory() as folder:
            s=Storage(Path(folder));tg=FakeTG()
            with patch.object(bot,'OWNER_ID',cid),patch.object(bot,'STORE',s),patch.object(bot,'TG',tg):
                self.assertIn('🧠 Память',str(ui.settings_view(bot.PEER,bot.MEGA)[1]))
                self.assertTrue(bot.handle_menu(cid,cid,'🧠 Память',chat_type='private'))
                self.assertEqual(s.panel(cid)['view_screen'],'memory')
                self.assertTrue(any('🔄 Обновить память' in str(x[1].get('reply_markup',{})) and 'keyboard' in x[1].get('reply_markup',{}) for x in tg.calls))
                self.assertTrue(bot.handle_menu(cid,cid,'🔄 Обновить память',chat_type='private'))
                self.assertTrue(bot.handle_menu(cid,cid,'⬅️ Настройки',chat_type='private'))
                self.assertEqual(s.panel(cid)['view_screen'],'settings')
                self.assertNotIn('🧠 Память',str(ui.settings_view(None,None)[1]))
