"""A delayed leader-only pass must recheck permission before entering service."""
import asyncio

import pytest

from services import service_supervisor as ss


@pytest.mark.parametrize("delayed", ["first", "retry"])
def test_leadership_is_rechecked_at_delayed_service_admission(monkeypatch, delayed):
    async def scenario():
        leader = True
        reached_delay = asyncio.Event()
        release_delay = asyncio.Event()
        poll_ready = asyncio.Event()
        release_poll = asyncio.Event()
        resumed_poll = asyncio.Event()
        started = asyncio.Event()
        starts = 0
        delay_calls = 0
        original_sleep = asyncio.sleep

        async def controlled_sleep(delay):
            nonlocal delay_calls
            if delay == 8741 and not delay_calls:
                delay_calls += 1
                reached_delay.set()
                await release_delay.wait()
            elif delay == 9931:
                poll_ready.set()
                await release_poll.wait()
                resumed_poll.set()
                await original_sleep(0)
            else:
                await original_sleep(0)

        monkeypatch.setattr(ss.asyncio, "sleep", controlled_sleep)

        async def service():
            nonlocal starts
            starts += 1
            if delayed == "retry" and starts == 1:
                raise RuntimeError("synthetic service failure")
            started.set()
            await asyncio.Event().wait()

        wrapper = asyncio.create_task(ss.supervise_while_leader(
            "leader_admission_probe", service, is_leader=lambda: leader,
            poll_s=9931, start_delay=8741 if delayed == "first" else 0,
            restart_delay=8741))
        before_loss = int(delayed == "retry")
        try:
            await asyncio.wait_for(reached_delay.wait(), 1)
            await asyncio.wait_for(poll_ready.wait(), 1)
            leader = False
            release_delay.set()
            # Allow the delayed admission and created task to run while the
            # outer leadership monitor is intentionally still suspended.
            for _ in range(6):
                await original_sleep(0)
            assert starts == before_loss
            assert not started.is_set()

            leader = True
            release_poll.set()
            await asyncio.wait_for(resumed_poll.wait(), 1)
            await asyncio.wait_for(started.wait(), 1)
            assert starts == before_loss + 1
        finally:
            release_delay.set()
            release_poll.set()
            wrapper.cancel()
            await asyncio.gather(wrapper, return_exceptions=True)

    asyncio.run(scenario())
