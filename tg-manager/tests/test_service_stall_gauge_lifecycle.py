"""An exited service no longer reports its former outstanding stall."""
import asyncio

from services import metrics
from services import service_supervisor as ss


async def test_stall_gauge_clears_after_supervisor_stop():
    metrics.reset()
    entered = asyncio.Event()
    async def hung():
        entered.set()
        await asyncio.get_running_loop().create_future()
    task = asyncio.create_task(ss.supervise("stall-gauge-fixture", hung))
    gauge = 'infragram_service_stalled_seconds{service="stall-gauge-fixture"}'
    try:
        await asyncio.wait_for(entered.wait(), 2)
        watch = ss.StallWatch(stall_after=10)
        assert await watch.check_once(now=100) == []
        assert await watch.check_once(now=120) == ["stall-gauge-fixture"]
        assert metrics.snapshot()["gauges"][gauge] == 20
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        assert "stall-gauge-fixture" not in ss._RUNNING
        assert await watch.check_once(now=130) == []
        assert metrics.snapshot()["gauges"][gauge] == 0
        assert metrics.snapshot()["counters"][
            'infragram_service_stalls_total{service="stall-gauge-fixture"}'
        ] == 1
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        metrics.reset()
