"""The leader wrapper owns shutdown until the service finishes cleanup."""
import asyncio

import pytest

from services import service_supervisor as ss


@pytest.mark.parametrize("leader_lost_first", [False, True])
def test_cancellation_joins_cleanup_without_restart(leader_lost_first):
    async def scenario():
        leader = True
        entered = asyncio.Event()
        cleaning = asyncio.Event()
        finish = asyncio.Event()
        cleaned = asyncio.Event()
        starts = 0
        child = None

        async def service():
            nonlocal starts, child
            starts += 1
            child = asyncio.current_task()
            entered.set()
            try:
                await asyncio.Event().wait()
            finally:
                cleaning.set()
                await finish.wait()
                cleaned.set()

        wrapper = asyncio.create_task(ss.supervise_while_leader(
            "leader_shutdown_probe", service, is_leader=lambda: leader,
            poll_s=0.001))
        try:
            await asyncio.wait_for(entered.wait(), 1)
            if leader_lost_first:
                leader = False
                await asyncio.wait_for(cleaning.wait(), 1)
                leader = True
            wrapper.cancel()
            await asyncio.wait_for(cleaning.wait(), 1)
            await asyncio.sleep(0)
            assert not wrapper.done()
            assert child is not None and not child.done()
            # A second shutdown request must not interrupt child cleanup.
            wrapper.cancel()
            await asyncio.sleep(0)
            assert not wrapper.done()
            assert not child.done()
            finish.set()
            done, _ = await asyncio.wait({wrapper}, timeout=1)
            assert wrapper in done
            with pytest.raises(asyncio.CancelledError):
                wrapper.result()
            assert cleaned.is_set()
            assert starts == 1
        finally:
            finish.set()
            leader = False
            for _ in range(3):
                if wrapper.done():
                    break
                wrapper.cancel()
                await asyncio.wait({wrapper}, timeout=0.02)
            if wrapper.done() and not wrapper.cancelled():
                wrapper.exception()

    asyncio.run(scenario())
