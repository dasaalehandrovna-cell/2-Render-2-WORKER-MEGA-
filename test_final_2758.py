import unittest
from unittest.mock import patch,Mock
import google_auto as auto
import google_menu as gm
import google_sheets as gs
import google_live as live
import bot
from test_google_2732 import V32,CID,SID
from mega_rc import RcloneRC

class Requests(V32):
    def test_new_manual_request_survives_old_ack(self):
        session=auto.Session(SID);session.control_ready=True;session.all=Mock(initial=False)
        session.all.sheet.url.return_value='https://example.invalid';auto.ALL_SESSIONS[CID]=session
        auto.request_all(CID);old=auto.ALL_REQUESTS[CID]
        def drain(*args):auto.request_all(CID);return 0
        session.all.drain.side_effect=drain
        with patch.object(gm,'mode_enabled',return_value=True),patch.object(gm,'_notify'):
            auto.sync_chat(bot,CID,SID,'all')
        self.assertIn(CID,auto.ALL_REQUESTS);self.assertIsNot(auto.ALL_REQUESTS[CID],old)
    def test_manual_request_restored_on_failure(self):
        session=auto.Session(SID);session.control_ready=True;session.all=Mock(initial=False);auto.ALL_SESSIONS[CID]=session
        auto.request_all(CID);old=auto.ALL_REQUESTS[CID];session.all.drain.side_effect=gs.GoogleError('temporary')
        with patch.object(gm,'mode_enabled',return_value=True):auto.sync_chat(bot,CID,SID,'all')
        self.assertIs(auto.ALL_REQUESTS[CID],old)

class RC(unittest.TestCase):
    def test_ready_session_does_not_lock(self):
        rc=RcloneRC('unused',{});proc=Mock();proc.poll.return_value=None;session=(proc,123,'auth');rc._session=session
        rc._lock.acquire()
        try:self.assertIs(rc.ensure_started(),session)
        finally:rc._lock.release();rc._session=None

if __name__=='__main__':unittest.main()
