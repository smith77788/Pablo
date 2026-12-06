"""Exercise two PostgreSQL sessions without calling the Telegram network."""

import asyncio
import os

import asyncpg
import pytest

from services.telegram_polling_lease import polling_lock_key, run_exclusive_polling


class FakePoller:
    def __init__(self):
        self.started = asyncio.Event()
        self.stop_requested = asyncio.Event()
        self.allow_stop = asyncio.Event()
        self.stopped = asyncio.Event()

    async def start(self):
        self.started.set()
        await self.stop_requested.wait()
        await self.allow_stop.wait()
        self.stopped.set()

    async def stop(self):
        self.stop_requested.set()
        await self.stopped.wait()


def test_lock_key_is_independent_of_process_and_namespaced_by_bot():
    assert polling_lock_key(22) == polling_lock_key(22)
    assert polling_lock_key(22) != polling_lock_key(23)
    assert -(2**63) <= polling_lock_key(22) < 2**63


@pytest.mark.asyncio
async def test_db_unavailable_never_enters_telegram():
    tried = asyncio.Event()

    class DbDown:
        def acquire(self, **_):
            tried.set()
            raise OSError("synthetic database outage")

    poller = FakePoller()
    task = asyncio.create_task(run_exclusive_polling(DbDown(), 22, poller.start, poller.stop))
    try:
        await asyncio.wait_for(tried.wait(), 1)
        assert not poller.started.is_set()
        assert not poller.stop_requested.is_set()
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("handover", ["graceful", "ordinary-stop", "connection-terminated", "waiter-cancelled"])
async def test_two_replicas_share_one_lock_for_the_same_bot(handover):
    dsn = os.getenv("INFRAGRAM_TEST_DSN")
    if not dsn:
        pytest.skip("requires a disposable PostgreSQL database")
    first, second = FakePoller(), FakePoller()
    first_name = "synthetic-telegram-poll-owner"
    tasks = []
    async with (
        asyncpg.create_pool(dsn, min_size=1, max_size=1,
                            server_settings={"application_name": first_name}) as first_pool,
        asyncpg.create_pool(dsn, min_size=1, max_size=1) as second_pool,
    ):
        options = dict(retry_interval=.04, watchdog_interval=.04, db_timeout=.25)
        original = asyncio.create_task(run_exclusive_polling(first_pool, 19263931, first.start, first.stop, **options))
        tasks.append(original)
        try:
            await asyncio.wait_for(first.started.wait(), 2)
            replacement = asyncio.create_task(run_exclusive_polling(second_pool, 19263931, second.start, second.stop, **options))
            tasks.append(replacement)
            await asyncio.sleep(.15)
            assert not second.started.is_set()

            if handover == "waiter-cancelled":
                replacement.cancel()
                await asyncio.gather(replacement, return_exceptions=True)
                assert not first.stop_requested.is_set()
                assert not second.started.is_set()
                return

            if handover in ("graceful", "ordinary-stop"):
                if handover == "graceful":
                    original.cancel()
                else:
                    first.stop_requested.set()
                await asyncio.wait_for(first.stop_requested.wait(), 2)
                # A waiting replica cannot take ownership while the previous
                # poller is still draining its active getUpdates.
                await asyncio.sleep(.15)
                assert not second.started.is_set()
                first.allow_stop.set()
                await asyncio.wait_for(first.stopped.wait(), 2)
                if handover == "ordinary-stop":
                    await asyncio.wait_for(original, 2)
            else:
                first.allow_stop.set()
                async with asyncpg.create_pool(dsn, min_size=1, max_size=1) as admin:
                    killed = await admin.fetchval(
                        """SELECT pg_terminate_backend(pid) FROM pg_stat_activity
                           WHERE datname=current_database() AND application_name=$1
                           AND pid<>pg_backend_pid()""",
                        first_name,
                    )
                    assert killed is True
                await asyncio.wait_for(first.stopped.wait(), 2)
                original.cancel()

            await asyncio.wait_for(second.started.wait(), 2)
        finally:
            first.allow_stop.set()
            second.allow_stop.set()
            for t in tasks:
                if not t.cancelling():
                    t.cancel()
            await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), 3)
