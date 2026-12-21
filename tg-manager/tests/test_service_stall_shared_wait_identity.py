"""A new child cannot inherit stall time for a shared awaited result."""
import asyncio

from services import metrics
from services import service_supervisor as ss


async def test_new_child_gets_its_own_stall_window_on_shared_wait(monkeypatch):
    running, restarts = {}, {}
    monkeypatch.setattr(ss, "_RUNNING", running)
    monkeypatch.setattr(ss, "_RESTART_REQUESTED", restarts)
    metrics.reset()
    name = "shared-result-fixture"
    ready_old, ready_new = asyncio.Event(), asyncio.Event()
    result = asyncio.get_running_loop().create_future()

    async def wait(ready):
        ready.set()
        await result

    tasks = []
    try:
        old = asyncio.create_task(wait(ready_old))
        tasks.append(old)
        running[name] = old
        await asyncio.wait_for(ready_old.wait(), 2)
        watch = ss.StallWatch(stall_after=10, restart_after=10)
        assert await watch.check_once(now=100) == []

        new = asyncio.create_task(wait(ready_new))
        tasks.append(new)
        running[name] = new
        await asyncio.wait_for(ready_new.wait(), 2)
        assert await watch.check_once(now=120) == []
        assert new.cancelling() == 0 and not result.cancelled()
        gauge = 'infragram_service_stalled_seconds{service="shared-result-fixture"}'
        assert metrics.snapshot()["gauges"][gauge] == 0
        assert not restarts

        assert await watch.check_once(now=125) == []
        assert await watch.check_once(now=131) == [name]
        assert new.cancelling() == 1
        assert dict(restarts) == {new: True}

        running.pop(name)
        assert await watch.check_once(now=140) == []
        assert name not in watch._reported and name not in watch._restarted
        assert metrics.snapshot()["gauges"][gauge] == 0
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        metrics.reset()
