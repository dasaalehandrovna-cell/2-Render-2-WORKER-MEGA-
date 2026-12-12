import asyncio
import tempfile
import threading
import time
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
import fast_engine
from storage import Storage,SQL_TRACE
from mega_backup import MegaSnapshots
from finance_parser import Transaction


def test_dashboard_uses_one_connection_and_exact_totals():
    with tempfile.TemporaryDirectory() as tmp:
        s=Storage(tmp)
        s.add_transaction(123,'test:1','2026-12-08',Transaction(12500,'ARS','test',False),1)
        trace={'opens':0,'connect_ms':0}
        t=SQL_TRACE.set(trace)
        try:currency,codes,summary,rows,more,reserve,count=s.dashboard_data(123,'2026-12-08','ARS')
        finally:SQL_TRACE.reset(t)
        assert trace['opens']==1 and summary['chat_balance']==12500 and count==1
        assert rows[0]['amount_minor']==12500 and not more and currency in codes


def test_callback_stats_is_bounded():
    with patch.object(fast_engine,'CALLBACK_SAMPLES',fast_engine.deque(maxlen=512)):
        for i in range(1,601):fast_engine.record_callback(i,2,1)
        s=fast_engine.callback_stats()
        assert s['samples']==512 and s['max_ms']==600 and s['p95_ms']==575 and s['avg_sqlite_opens']==2


def test_clean_snapshot_skips_only_unchanged_business_rows():
    with tempfile.TemporaryDirectory() as tmp:
        s=Storage(tmp);m=MegaSnapshots(tmp,environ={})
        s.add_transaction(123,'test:1','2026-12-08',Transaction(12500,'ARS','test',False),1)
        with closing(s.connect(123)) as db:seq=db.execute("SELECT seq FROM sqlite_sequence WHERE name='critical_events'").fetchone()[0]
        m._snapshot_checkpoints={('chat_123','finance'):seq};m.last_full_uploaded=time.time()
        assert m._unchanged_since_full()
        s.add_transaction(123,'test:2','2026-12-08',Transaction(100,'ARS','change',False),2)
        assert not m._unchanged_since_full()


def test_heavy_lane_never_queues():
    async def run():
        lane=fast_engine.DirectHeavy(1);gate=threading.Event();started=threading.Event()
        def slow():started.set();gate.wait(3);return 42
        t=asyncio.create_task(lane.run(slow))
        try:
            for _ in range(100):
                if started.is_set():break
                await asyncio.sleep(.01)
            assert started.is_set()
            try:await lane.run(lambda:None)
            except fast_engine.HeavyBusy:pass
            else:raise AssertionError('queued heavy operation')
            assert await asyncio.to_thread(lambda:'normal')=='normal'
        finally:gate.set()
        assert await t==42 and lane.active==0
    asyncio.run(run())


def test_restore_scope_independent_chats():
    from types import SimpleNamespace
    import mini_app
    b=SimpleNamespace(STORE=SimpleNamespace(finance_id=lambda cid: 10 if cid in (10,20) else cid),RESTORE_BUSY={20},RESTORE_ACTIVE_JOBS={})
    assert mini_app.restore_scope_busy(b,10)
    assert not mini_app.restore_scope_busy(b,30)
    b.RESTORE_ACTIVE_JOBS[20]={'scope':'all'}
    assert mini_app.restore_scope_busy(b,30)


def test_unified_owners_concurrent_transactions():
    with tempfile.TemporaryDirectory() as tmp:
        s=Storage(tmp);s.scope_resolver=lambda cid: 10 if cid in (10,20) else cid
        with closing(s.connect(10)):pass
        barrier=threading.Barrier(2);errors=[]
        def worker(cid):
            try:
                barrier.wait(timeout=2)
                for i in range(20):s.add_transaction(cid,f'test:{cid}:{i}','2026-12-08',Transaction(100,'ARS','parallel',False),i+1)
            except Exception as exc:errors.append(exc)
        a=threading.Thread(target=worker,args=(10,));b=threading.Thread(target=worker,args=(20,));a.start();b.start();a.join(10);b.join(10)
        assert not a.is_alive() and not b.is_alive() and not errors
        assert s.summary(10,'2026-12-08','ARS')['chat_balance']==4000
        assert s.summary(20,'2026-12-08','ARS')['chat_balance']==4000
        assert s.day_operation_count(10,'2026-12-08','ARS')==40
