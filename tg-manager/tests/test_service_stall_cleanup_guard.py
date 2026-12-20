"""The stall watcher must not abort a service's already-running cleanup."""
import asyncio

import pytest
from services import metrics
from services import service_supervisor as ss


@pytest.mark.asyncio
@pytest.mark.parametrize("first_cancel", ["shutdown", "stall"])
async def test_stall_watch_preserves_the_first_cancellation_and_cleanup(monkeypatch, first_cancel):
    monkeypatch.setattr(ss, "_RUNNING", {})
    monkeypatch.setattr(ss, "_RESTART_REQUESTED", {})
    reports = []

    async def report(_alerter, _key, text):
        reports.append(text)

    monkeypatch.setattr(ss, "safe_alert", report)
    metrics.reset()
    entered = asyncio.Event()
    draining = asyncio.Event()
    cleaned = asyncio.Event()
    finish = asyncio.get_running_loop().create_future()
    name = "synthetic-draining-service"

    async def worker():
        entered.set()
        try:
            await asyncio.get_running_loop().create_future()
        except asyncio.CancelledError:
            draining.set()
            await finish
            cleaned.set()
            raise

    supervisor = asyncio.create_task(ss.supervise(name, worker, restart_delay=0))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        child = ss._RUNNING[name]
        if first_cancel == "shutdown":
            supervisor.cancel()
        else:
            assert ss.request_restart(name)
        await asyncio.wait_for(draining.wait(), 2)
        assert child.cancelling() == 1

        watch = ss.StallWatch(stall_after=10, restart_after=10)
        assert await watch.check_once(now=100) == []
        assert await watch.check_once(now=120) == [name]
        assert len(reports) == 1 and "Повторная отмена не отправлена." in reports[0]

        assert child.cancelling() == 1
        assert not finish.cancelled()
        assert ss._RESTART_REQUESTED.get(child, False) == (first_cancel == "stall")
        assert metrics.snapshot()["counters"].get(
            'infragram_service_restarts_total{service="synthetic-draining-service"}', 0,
        ) == 0
        finish.set_result(None)
        await asyncio.wait_for(cleaned.wait(), 2)
    finally:
        if not finish.done():
            finish.set_result(None)
        supervisor.cancel()
        await asyncio.gather(supervisor, return_exceptions=True)
        metrics.reset()
