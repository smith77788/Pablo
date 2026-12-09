"""The health-wake mailbox never delivers outside its own worker window."""
import asyncio

from services.owner_health_hint import listen, offer


def test_owner_check_hint_is_bounded_exact_and_one_shot():
    async def run():
        pool, other = object(), object()
        offer(500, pool=pool)
        with listen(pool) as box:
            with listen(pool) as second:
                assert second is None
            offer(501, pool=other)
            for invalid in (False, -1, 2**63, "123", 0):
                offer(invalid, pool=pool)
            for op_id in range(1, 34):
                offer(op_id, pool=pool)
                offer(op_id, pool=pool)
            assert set(await box.take(1)) == set(range(1, 33))
            offer(502, pool=pool)
            assert set(box.ids) == set(range(1, 33))
        with listen(pool) as another_window:
            assert await another_window.take(0.01) == []
    asyncio.run(run())


def test_owner_check_window_releases_listener_on_cancel():
    async def run():
        pool = object()
        entered = asyncio.Event()

        async def wait():
            with listen(pool) as box:
                entered.set()
                await box.take(10)

        task = asyncio.create_task(wait())
        await entered.wait()
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        with listen(pool) as new_window:
            offer(1, pool=pool)
            assert await new_window.take(1) == [1]
    asyncio.run(run())
