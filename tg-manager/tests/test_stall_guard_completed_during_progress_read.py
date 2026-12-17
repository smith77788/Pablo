"""A completed local child is authoritative when a watchdog read is stale."""
import asyncio
from types import SimpleNamespace

import pytest

from services import op_worker


@pytest.mark.parametrize("completes", [True, False])
def test_progress_read_does_not_reclassify_a_completed_child(monkeypatch, completes):
    async def scenario():
        release = asyncio.Event()
        finished = asyncio.Event()
        now = 1.0
        reads = 0
        stalls = []

        async def worker():
            await release.wait()
            finished.set()
            return {"status": "done", "receipt": "synthetic"}

        async def progress(_pool, query, *_args, **_kwargs):
            nonlocal now, reads
            assert "SELECT done_items" in query
            reads += 1
            if reads == 2:
                if completes:
                    release.set()
                    await finished.wait()
                now = 2.0
            return {"done_items": 5}

        async def describe(_pool, op_id, done, _elapsed):
            stalls.append((op_id, done))
            return "synthetic no progress"

        monkeypatch.setattr(op_worker, "time", SimpleNamespace(monotonic=lambda: now))
        monkeypatch.setattr(op_worker, "_OP_STALL_POLL_S", 0.002)
        monkeypatch.setattr(op_worker, "_OP_STALL_MIN", 0.5 / 60)
        monkeypatch.setattr(op_worker, "_declared_pause_until", {})
        monkeypatch.setattr(op_worker, "_safe_fetchrow", progress)
        monkeypatch.setattr(op_worker, "_describe_stall", describe)
        monkeypatch.setattr(op_worker, "_reliability_metric", lambda *_a, **_k: None)

        async def run():
            return await op_worker._run_with_stall_guard(object(), worker(), 71, "synthetic", 5.0)

        if completes:
            assert await run() == {"status": "done", "receipt": "synthetic"}
            assert stalls == []
        else:
            with pytest.raises(op_worker._OpStalled):
                await run()
            assert stalls == [(71, 5)]
        assert reads == 2

    asyncio.run(asyncio.wait_for(scenario(), timeout=3.0))
