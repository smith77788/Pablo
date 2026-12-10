"""Overlapping stop signals must not interrupt the first handler's durable cleanup."""
import asyncio
import os

import asyncpg
import pytest
from services import op_worker as worker

DSN = os.getenv("INFRAGRAM_TEST_DSN")
pytestmark = pytest.mark.skipif(not DSN, reason="requires disposable PostgreSQL")


@pytest.mark.parametrize("order", ["inner-first", "outer-first", "single", "natural-timeout-first-stop"])
def test_nested_stop_persists_receipt_before_marking_the_handler_done(monkeypatch, order):
    async def exercise():
        conn = await asyncpg.connect(DSN)
        await conn.execute("CREATE TEMP TABLE stop_receipt (kind TEXT NOT NULL)")
        monkeypatch.setattr(worker, "_active_lock", asyncio.Lock())
        monkeypatch.setattr(worker, "_active_op_tasks", set())
        monkeypatch.setattr(worker, "_active_op_ids", {731})
        await conn.execute("""CREATE TEMP TABLE operation_queue (
            id INT PRIMARY KEY, status TEXT NOT NULL, claimed_by TEXT NOT NULL, done_items INT DEFAULT 0)""")
        await conn.execute("INSERT INTO operation_queue(id,status,claimed_by) VALUES (731,'running','fixture-successor')")
        entered, cleaning, allow_write = asyncio.Event(), asyncio.Event(), asyncio.Event()
        inner = outer = None

        async def handler():
            nonlocal inner
            inner = asyncio.current_task()
            entered.set()
            try:
                await asyncio.Future()
            finally:
                cleaning.set()
                await allow_write.wait()
                await conn.execute("INSERT INTO stop_receipt VALUES ('settled')")

        try:
            # Create the real nested task through the same entry used at dispatch.
            natural = order == "natural-timeout-first-stop"
            outer = asyncio.create_task(worker._run_with_stall_guard(
                conn, handler(), 731, "check_accounts_health", .03 if natural else 60), name="op:731")
            worker._active_op_tasks.add(outer)
            await asyncio.wait_for(entered.wait(), 1)
            assert inner is not None
            if order == "inner-first":
                inner.cancel()
                await asyncio.wait_for(cleaning.wait(), 1)
            if not natural:
                outer.cancel()
            await asyncio.wait_for(cleaning.wait(), 1)
            if natural:
                assert outer not in worker._op_awaiting_child_cleanup
                # A first real ownership stop must replace the natural TimeoutError
                # before an upstream timeout handler can reset the successor.
                assert await worker._fence_lost_ops(conn) == [731]
                with pytest.raises(asyncio.CancelledError):
                    await asyncio.wait_for(asyncio.shield(outer), .2)
                assert inner.cancelling() == 1
                assert await conn.fetchval("SELECT claimed_by FROM operation_queue") == "fixture-successor"
                assert await conn.fetchval("SELECT count(*) FROM stop_receipt") == 0
                allow_write.set()
                await asyncio.gather(inner, return_exceptions=True)
                assert await conn.fetchval("SELECT count(*) FROM stop_receipt") == 1
                return
            if order == "outer-first":
                assert await worker._fence_lost_ops(conn) == [731]
            # Give the actual wrapper its turn while the SQL cleanup is blocked.
            await asyncio.sleep(.001)
            assert not inner.done(), "a second cancel interrupted the only cleanup"
            assert inner.cancelling() == 1
            assert not outer.done(), "the wrapper abandoned its original cleanup wait"
            assert outer in worker._op_awaiting_child_cleanup
            assert await conn.fetchval("SELECT count(*) FROM stop_receipt") == 0
            allow_write.set()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(outer, 1)
            assert outer not in worker._op_awaiting_child_cleanup
            assert await conn.fetchval("SELECT count(*) FROM stop_receipt") == 1
        finally:
            allow_write.set()
            await asyncio.gather(*(t for t in (inner, outer) if t), return_exceptions=True)
            await conn.close()

    asyncio.run(exercise())
