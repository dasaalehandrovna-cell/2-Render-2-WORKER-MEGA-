"""Restore-to-cloud priority and fail-closed reconnect regression coverage."""
import sqlite3
import time
from pathlib import Path
from unittest.mock import patch
import pytest
import mini_recovery as m
from mega_backup import MegaSnapshots
from mega_restore_v275 import _checkpoint, ColdRestoreError
from storage import Storage
from finance_parser import Transaction
import test_mini_recovery_2779 as recovery_fixture


def test_priority_request_survives_disconnect_and_generation(tmp_path):
    mega=m.new_mega(tmp_path,{'MEGA_ENABLED':'1'})
    assert mega.queue_restore_snapshot(['chat_1/finance.sqlite3'])=='waiting_connection'
    old=mega.pending_restore()
    same=m.new_mega(tmp_path,{'MEGA_ENABLED':'1'})
    assert same.pending_restore()==old
    same.queue_restore_snapshot(['chat_2/ui.sqlite3'])
    same.finish_restore_snapshot(old)
    assert set(same.pending_restore()['modules'])=={'chat_1/finance.sqlite3','chat_2/ui.sqlite3'}
    same.finish_restore_snapshot(same.pending_restore())
    assert same.pending_restore() is None


def test_conflicting_unrestored_cloud_is_not_published(tmp_path):
    local=tmp_path/'local';remote=tmp_path/'remote'
    Storage(local).add_transaction(1,'local','2026-12-01',Transaction(100,'ARS','local',False),1)
    Storage(remote).add_transaction(1,'cloud','2026-12-01',Transaction(200,'ARS','cloud',False),1)
    mega=m.new_mega(local,{'MEGA_ENABLED':'1'})
    with pytest.raises(ColdRestoreError,match='REMOTE_DATA_CONFLICT'):
        m._verify_manual_base(mega,None,remote,{'modules':[]})
    assert Storage(local).transaction_by_key(1,'local')
    assert Storage(remote).transaction_by_key(1,'cloud')


def test_missing_cloud_module_is_not_overwritten(tmp_path):
    local=tmp_path/'local';remote=tmp_path/'remote';local.mkdir()
    Storage(remote).add_transaction(1,'cloud','2026-12-01',Transaction(200,'ARS','cloud',False),1)
    mega=m.new_mega(local,{'MEGA_ENABLED':'1'})
    with pytest.raises(ColdRestoreError,match='MISSING_REMOTE_MODULE'):
        m._verify_manual_base(mega,None,remote,{'modules':['chat_1/finance.sqlite3']})


def test_authoritative_restore_rebases_checkpoint(tmp_path):
    local=tmp_path/'local';remote=tmp_path/'remote'
    for i in range(4):Storage(remote).add_transaction(1,'cloud'+str(i),'2026-12-01',Transaction(200,'ARS','cloud',False),i)
    Storage(local).add_transaction(1,'manual','2026-12-01',Transaction(100,'ARS','manual',False),1)
    mega=m.new_mega(local,{'MEGA_ENABLED':'1'})
    files=m.local_files(remote);paths=[p.relative_to(remote).as_posix() for p in files]
    m._verify_manual_base(mega,None,remote,{'modules':paths})
    for p in files:assert _checkpoint(local/p.relative_to(remote))>_checkpoint(p)
    assert Storage(local).transaction_by_key(1,'manual')
    assert not Storage(local).transaction_by_key(1,'cloud0')


class ManualCloud(recovery_fixture.MiniRecovery):
    def test_reconnect_upload_then_cold_restore(self):
        # Real SQLite and file-backed fake remote; no network credentials.
        self.seed()
        # Existing own cloud base, with older local data intentionally replaced.
        shutil=__import__('shutil')
        shutil.copytree(self.cloud/'original',self.cloud/m.OWN_DIR)
        store=Storage(self.local);store.add_transaction(self.cid,'manual','2026-12-01',Transaction(990,'ARS','restored',False),1)
        from forwarding_sql import ForwardStore
        ForwardStore(self.local,self.cid).set_setting(self.cid,'finance_mode','visible')
        mega=m.new_mega(self.local,self.env)
        modules=[p.relative_to(self.local).as_posix() for p in m.local_files(self.local)]
        self.assertEqual(mega.queue_restore_snapshot(modules),'waiting_connection')
        before=self.hashes(self.cloud/m.OWN_DIR)
        with patch.object(MegaSnapshots,'_setup',lambda worker:self.setup(worker)),patch.object(m,'restore_from_mega',side_effect=ColdRestoreError('MEGA_RESTORE_NETWORK_OR_TIMEOUT')),patch.object(MegaSnapshots,'start') as start:
            self.assertFalse(m.reconnect_after_manual(mega));start.assert_not_called()
        self.assertEqual(before,self.hashes(self.cloud/m.OWN_DIR))
        self.assertTrue(mega.pending_restore())
        with patch.object(MegaSnapshots,'_setup',lambda worker:self.setup(worker)),patch.object(MegaSnapshots,'start',return_value=True):
            self.assertTrue(m.reconnect_after_manual(mega))
        req=mega.pending_restore();self.assertTrue(req)
        time.sleep(1.05)  # ensure a later timestamp than the seeded snapshot
        self.assertGreater(mega.snapshot(),0);mega.finish_restore_snapshot(req)
        self.assertIsNone(mega.pending_restore())
        newest=mega._active_stamp
        root=self.cloud/m.OWN_DIR/'finance_2_6'
        # Verify the published manifest points to all restored modules.
        import json,gzip
        marker=json.loads((root/newest/'manifest.json').read_text())
        self.assertTrue(marker['complete'])
        with gzip.open(root/newest/f'chat_{self.cid}/finance.sqlite3.gz','rb') as f:
            check=self.root/'check.sqlite3';check.write_bytes(f.read())
        with sqlite3.connect(check) as db:self.assertEqual(db.execute("SELECT amount_minor FROM ledger WHERE event_key='manual'").fetchone()[0],990)

        recovered=self.root/'cold_after_manual'
        cold=m.new_mega(recovered,self.env)
        with patch.object(MegaSnapshots,'_setup',lambda worker:self.setup(worker)),patch.object(MegaSnapshots,'start',return_value=True):
            result=m.recover(cold,timeout=15)
        self.assertEqual(result['state'],'ready',result)
        self.assertEqual(Storage(recovered).transaction_by_key(self.cid,'manual')['amount_minor'],990)
        self.assertIsNone(Storage(recovered).transaction_by_key(self.cid,'test'))


def test_ready_queues_immediate_snapshot(tmp_path):
    mega=m.new_mega(tmp_path,{'MEGA_ENABLED':'1'})
    from unittest.mock import Mock
    mega._worker=Mock();mega._worker.is_alive.return_value=True;mega._rclone_env={}
    mega.next_retry=123456789
    assert mega.queue_restore_snapshot()=='queued'
    assert mega.urgent_snapshot.is_set() and mega.snapshot_wake.is_set()
    assert mega.next_retry==0 and mega.pending_restore()
