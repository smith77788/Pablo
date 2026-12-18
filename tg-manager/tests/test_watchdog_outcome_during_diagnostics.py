"""A read-only diagnostics wait cannot replace a completed child result."""
import asyncio
from types import SimpleNamespace

import pytest

from services import op_worker


@pytest.mark.parametrize("outcome", [
    "success", "failure", "hung", "observed_after_deadline", "cancelled", "child_cancelled",
])
def test_stall_diagnostics_does_not_discard_a_completed_result(monkeypatch, outcome):
    """Use event barriers and a local clock, without relying on CPU latency."""
    async def scenario():
        complete = asyncio.Event()
        after_completion = asyncio.Event()
        now = [0.]
        reads = 0
        reports = []
        journal = []
        stored_result = {"status": "done", "done": 5}
        original_failure = RuntimeError("synthetic child failed")

        async def wait_for(_shield, *, timeout):
            # Advance the logical poll without sleep while the child is pending.
            _shield.cancel()  # wait_for times out the shield, not the child
            raise asyncio.TimeoutError

        async def read(pool, query, *args, **kwargs):
            if "SELECT total_items" in query:
                await diagnostic_barrier()
                return {"total_items": 10}
            if "FROM operation_log" in query:
                return {"target": "synthetic", "status": "ok"}
            nonlocal reads
            reads += 1
            now[0] = float(reads)
            return {"done_items": 5}

        async def run():
            await complete.wait()
            asyncio.get_running_loop().call_soon(after_completion.set)
            if outcome == "failure":
                raise original_failure
            if outcome == "child_cancelled":
                raise asyncio.CancelledError
            return stored_result

        async def diagnostic_barrier():
            if outcome in {"success", "failure", "observed_after_deadline", "child_cancelled"}:
                complete.set()
                await after_completion.wait()
            if outcome == "observed_after_deadline":
                now[0] = 101.0
            if outcome == "cancelled":
                task = asyncio.current_task()
                assert task is not None
                task.cancel()
                await asyncio.sleep(0)

        async def write(*args, **kwargs):
            journal.append(args)

        monkeypatch.setattr(op_worker, "time", SimpleNamespace(monotonic=lambda: now[0]))
        monkeypatch.setattr(op_worker, "asyncio", SimpleNamespace(**{**vars(asyncio), "wait_for": wait_for}))
        monkeypatch.setattr(op_worker, "_OP_STALL_MIN", 1 / 60)
        monkeypatch.setattr(op_worker, "_safe_fetchrow", read)
        monkeypatch.setattr(op_worker, "_journal_write", write)
        monkeypatch.setattr(op_worker, "_reliability_metric", lambda *a, **k: reports.append(a))
        if outcome == "success":
            assert await op_worker._run_with_stall_guard(None, run(), 1, "synthetic", 100) is stored_result
            assert reports == []
            assert journal == []
        elif outcome == "failure":
            with pytest.raises(RuntimeError) as seen:
                await op_worker._run_with_stall_guard(None, run(), 1, "synthetic", 100)
            assert seen.value is original_failure
            assert reports == []
            assert journal == []
        elif outcome == "cancelled":
            with pytest.raises(asyncio.CancelledError):
                await op_worker._run_with_stall_guard(None, run(), 1, "synthetic", 100)
            assert reports == []
            assert journal == []
        else:
            with pytest.raises(op_worker._OpStalled, match="сделано 5 из 10"):
                await op_worker._run_with_stall_guard(None, run(), 1, "synthetic", 100)
            assert reports == [("infragram_op_stalls_total",)]
            assert len(journal) == 1

    asyncio.run(scenario())
