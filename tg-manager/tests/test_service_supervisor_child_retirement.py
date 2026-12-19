"""A retiring supervisor must not discard its successor's bookkeeping."""
import asyncio

import pytest
from services import service_supervisor as supervisor


@pytest.mark.asyncio
@pytest.mark.parametrize("restart_pending", [False, True])
async def test_old_supervisor_cannot_retire_new_child(monkeypatch, restart_pending):
    monkeypatch.setattr(supervisor, "_RUNNING", {})
    monkeypatch.setattr(supervisor, "_RESTART_REQUESTED", type(supervisor._RESTART_REQUESTED)())
    name = "synthetic-owner-local-service"
    old_entered, old_finish, new_entered, new_finish, cancelling, finish_cancel, restarted = (
        asyncio.Event() for _ in range(7)
    )
    calls = 0

    async def old():
        old_entered.set()
        await old_finish.wait()

    async def new():
        nonlocal calls
        calls += 1
        if calls == 2:
            restarted.set()
        new_entered.set()
        try:
            await new_finish.wait()
        except asyncio.CancelledError:
            cancelling.set()
            await finish_cancel.wait()
            raise

    async def wait(event):
        await asyncio.wait_for(event.wait(), 2)

    older = asyncio.create_task(supervisor.supervise(name, old))
    newer = None
    try:
        await wait(old_entered)
        first = supervisor._RUNNING[name]
        newer = asyncio.create_task(supervisor.supervise(name, new, restart_delay=0))
        await wait(new_entered)
        replacement = supervisor._RUNNING[name]
        assert replacement is not first
        if restart_pending:
            assert supervisor.request_restart(name)
            await wait(cancelling)
        old_finish.set()
        await asyncio.wait_for(older, 2)
        assert supervisor._RUNNING.get(name) is replacement
        if restart_pending:
            finish_cancel.set()
            await wait(restarted)
            assert supervisor._RUNNING.get(name) is not replacement
            assert calls == 2
        else:
            assert not replacement.done() and calls == 1
        new_finish.set()
        await asyncio.wait_for(newer, 2)
        assert name not in supervisor._RUNNING
        assert not supervisor._RESTART_REQUESTED
    finally:
        old_finish.set()
        new_finish.set()
        finish_cancel.set()
        for task in (older, newer):
            if task is not None and not task.done():
                task.cancel()
        await asyncio.gather(*(task for task in (older, newer) if task is not None),
                             return_exceptions=True)
