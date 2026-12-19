"""Real route read API: directed pair, swap, history and no side effects."""
import tempfile,unittest
from contextlib import ExitStack
from unittest.mock import patch,Mock
import bot,mini_app
from storage import Storage
from test_google_live_2724 import CID

class Pair(unittest.TestCase):
    def test_directional_preview_is_read_only(self):
        with tempfile.TemporaryDirectory() as root,ExitStack() as stack:
            s=Storage(root)
            for k,v in [('STORE',s),('OWNER_ID',CID),('MEGA',Mock()),('RESTORE_BUSY',set()),('RESTORE_ACTIVE_JOBS',{})]:
                stack.enter_context(patch.object(bot,k,v))
            rules=bot.system_routes();a=-10011;b=-10022
            rules.remember(CID,'owner','private')
            rules.catalog_seen(a,'source','supergroup');rules.catalog_seen(b,'recipient','supergroup')
            rules.set_route(a,b,'finance',True);rules.set_route(b,a,'normal',True)
            def get(src,dst):
                return mini_app.data(bot,CID,{'action':'forward','chat':str(CID),'currency':'ARS','day':'2026-12-19','source':str(src),'target':str(dst)})
            first=get(a,b);reverse=get(b,a);again=get(a,b)
            self.assertTrue(first['route']['finance_enabled'])
            self.assertFalse(first['route']['normal_enabled'])
            self.assertTrue(reverse['route']['normal_enabled'])
            self.assertFalse(reverse['route']['finance_enabled'])
            self.assertEqual(first['route'],again['route'])
            self.assertEqual(rules.get_route(a,b),first['route'])
            self.assertEqual(rules.get_route(b,a),reverse['route'])
            self.assertIsNone(get(a,a)['route'])
if __name__=='__main__':unittest.main()
