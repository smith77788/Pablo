"""A stalled predecessor must not cause cancellation of its healthy successor."""
import asyncio

from services import metrics
from services import service_supervisor as ss


async def test_replacement_during_another_service_alert_is_not_restarted(monkeypatch):
    running = {}
    monkeypatch.setattr(ss, "_RUNNING", running)
    monkeypatch.setattr(ss, "_RESTART_REQUESTED", {})
    metrics.reset()
    alert_entered = asyncio.Event()
    alert_resume = asyncio.Event()
    old_waiting = [asyncio.Event(), asyncio.Event()]
    fresh_started = asyncio.Event()

    async def hung(started):
        started.set()
        await asyncio.get_running_loop().create_future()

    async def healthy():
        fresh_started.set()
        await asyncio.sleep(3600)

    async def alert(key, _message):
        if key == "svc-stalled:alert-fixture":
            alert_entered.set()
            await alert_resume.wait()

    first, old = [asyncio.create_task(hung(ev)) for ev in old_waiting]
    tasks = [first, old]
    running.update({"alert-fixture": first, "replacement-fixture": old})
    watch = ss.StallWatch(stall_after=10, restart_after=10, alert=alert)
    try:
        for ev in old_waiting:
            await asyncio.wait_for(ev.wait(), 2)
        assert await watch.check_once(now=100) == []
        scan = asyncio.create_task(watch.check_once(now=120))
        tasks.append(scan)
        await asyncio.wait_for(alert_entered.wait(), 2)
        fresh = asyncio.create_task(healthy())
        tasks.append(fresh)
        running["replacement-fixture"] = fresh
        await asyncio.wait_for(fresh_started.wait(), 2)
        alert_resume.set()
        reported = await asyncio.wait_for(scan, 2)
        assert not fresh.done(), "a fresh healthy task was cancelled using its predecessor’s stall"
        assert reported == ["alert-fixture"]
        assert "replacement-fixture" not in ss._RESTART_REQUESTED
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        metrics.reset()

async def test_finished_predecessor_does_not_unregister_real_supervisor_successor(monkeypatch):
    running = {}
    monkeypatch.setattr(ss, "_RUNNING", running)
    monkeypatch.setattr(ss, "_RESTART_REQUESTED", {})
    metrics.reset()
    trigger_started = asyncio.Event()
    predecessor_started = asyncio.Event()
    successor_started = asyncio.Event()
    release_predecessor = asyncio.Event()
    alert_entered = asyncio.Event()
    release_alert = asyncio.Event()
    passes = 0

    async def trigger():
        trigger_started.set()
        await asyncio.get_running_loop().create_future()

    async def watched_service():
        nonlocal passes
        passes += 1
        if passes == 1:
            predecessor_started.set()
            await release_predecessor.wait()
        else:
            successor_started.set()
            await asyncio.sleep(3600)

    async def alert(key, _message):
        if key == "svc-stalled:alert-fixture":
            alert_entered.set()
            await release_alert.wait()

    trigger_task = asyncio.create_task(trigger())
    running["alert-fixture"] = trigger_task
    supervisor = asyncio.create_task(ss.supervise(
        "replacement-fixture", watched_service, restart_delay=0, restart_on_return=True,
    ))
    tasks = [trigger_task, supervisor]
    watch = ss.StallWatch(stall_after=10, alert=alert)
    try:
        await asyncio.wait_for(trigger_started.wait(), 2)
        await asyncio.wait_for(predecessor_started.wait(), 2)
        predecessor = running["replacement-fixture"]
        assert await watch.check_once(now=100) == []
        scan = asyncio.create_task(watch.check_once(now=120))
        tasks.append(scan)
        await asyncio.wait_for(alert_entered.wait(), 2)
        release_predecessor.set()
        await asyncio.wait_for(successor_started.wait(), 2)
        successor = running["replacement-fixture"]
        assert predecessor.done() and successor is not predecessor
        release_alert.set()
        assert await asyncio.wait_for(scan, 2) == ["alert-fixture"]
        assert running.get("replacement-fixture") is successor
        assert not successor.done()
        assert "replacement-fixture" not in ss._RESTART_REQUESTED
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        metrics.reset()
