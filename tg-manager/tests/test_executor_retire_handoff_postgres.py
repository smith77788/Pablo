"""A process being torn down must not reclaim its released executor lease."""
import asyncpg
import pytest

from services import replica_guard
from tests.isolated_migrated_pg import migrated_local_dsn

__all__ = ["migrated_local_dsn"]


@pytest.mark.asyncio
@pytest.mark.parametrize("retire", [True, False], ids=["shutdown", "ordinary-release"])
async def test_released_executor_allows_only_an_eligible_process_to_take_the_lease(
    migrated_local_dsn, monkeypatch, retire,
):
    rg = replica_guard
    monkeypatch.setattr(rg, "_local_lease_windows", {})
    monkeypatch.setattr(rg, "_lease_held_by", None)
    monkeypatch.setattr(rg, "_lease_confirmed_at", 0.0)
    old, successor = "fixture-stopping-process", "fixture-successor-process"
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=4) as pool:
        assert await rg.acquire_executor_lease(pool, old)
        assert await rg.executor_lease_holder(pool) == old
        await rg.release_executor_lease(pool, old, retire=retire)
        assert await rg.executor_lease_holder(pool) is None
        assert not rg.holds_executor_lease()

        class UnusedDatabase:
            async def fetchrow(self, *_args):
                pytest.fail("a retired process must not attempt to claim the lease")

        if retire:
            # Simulate a queued factory wake arriving in the gap before any
            # successor has taken the row. The old process is already closing.
            assert not await rg.acquire_executor_lease(pool, old)
            assert await rg.executor_lease_holder(pool) is None
        else:
            # A routine relinquish is different from process shutdown.
            assert await rg.acquire_executor_lease(pool, old)
            await rg.release_executor_lease(pool, old, retire=True)
        assert await rg.acquire_executor_lease(pool, successor)
        assert not await rg.acquire_executor_lease(UnusedDatabase(), old)
        assert await rg.executor_lease_holder(pool) == successor
