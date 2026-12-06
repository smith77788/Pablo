"""One Telegram long-polling owner across replicas sharing PostgreSQL."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from hashlib import blake2b
import logging

import asyncpg

log = logging.getLogger(__name__)


def polling_lock_key(bot_id: int) -> int:
    """Signed PostgreSQL advisory key, stable and distinct for each bot."""
    digest = blake2b(f"infragram:telegram-polling:{bot_id}".encode(), digest_size=8)
    return int.from_bytes(digest.digest(), "big", signed=True)


async def _watch_connection(conn, interval: float, timeout: float) -> None:
    """Wake immediately on known disconnect, and also detect stalled links."""
    lost = asyncio.Event()

    def on_termination(_conn):
        lost.set()

    conn.add_termination_listener(on_termination)
    try:
        while not conn.is_closed():
            try:
                await asyncio.wait_for(lost.wait(), interval)
                return
            except TimeoutError:
                try:
                    await conn.fetchval("SELECT 1", timeout=timeout)
                except (asyncpg.PostgresError, asyncpg.InterfaceError, OSError, TimeoutError):
                    return
    finally:
        if not conn.is_closed():
            conn.remove_termination_listener(on_termination)


async def _hold(
    conn,
    start: Callable[[], Awaitable[None]],
    stop: Callable[[], Awaitable[None]],
    interval: float,
    timeout: float,
) -> bool:
    """Return True for ordinary shutdown, False after loss of ownership."""
    polling = asyncio.create_task(start(), name="telegram-polling")
    watch = asyncio.create_task(_watch_connection(conn, interval, timeout))
    try:
        done, _ = await asyncio.wait({polling, watch}, return_when=asyncio.FIRST_COMPLETED)
        if watch in done:
            await watch
            log.warning("Telegram polling lease connection lost; stopping polling")
            return False
        await polling
        return True
    finally:
        watch.cancel()
        await asyncio.gather(watch, return_exceptions=True)
        if not polling.done():
            # Aiogram's graceful stop drains its own getUpdates task.
            # Cancelling only the outer coroutine can orphan that task.
            stopping = asyncio.create_task(stop())
            try:
                done, _ = await asyncio.wait(
                    {polling, stopping}, return_when=asyncio.FIRST_COMPLETED,
                )
                if stopping in done:
                    try:
                        await stopping
                    except RuntimeError:
                        # Dispatcher hasn't started, or it exited just now.
                        polling.cancel()
            finally:
                stopping.cancel()
                await asyncio.gather(stopping, return_exceptions=True)
        await asyncio.gather(polling, return_exceptions=True)


async def run_exclusive_polling(
    pool,
    bot_id: int,
    start: Callable[[], Awaitable[None]],
    stop: Callable[[], Awaitable[None]],
    *,
    retry_interval: float = 2.0,
    watchdog_interval: float = 2.0,
    db_timeout: float = 3.0,
) -> None:
    """Keep polling behind a session advisory lock, independent of HTTP readiness.

    The connection stays checked out until polling stops. Never start when
    PostgreSQL is unavailable. The owner on a terminated session stops; another
    replica may then acquire. No schema change and no wall-clock lease expiry.
    """
    key = polling_lock_key(bot_id)
    reported_wait = False
    while True:
        try:
            async with pool.acquire(timeout=db_timeout) as conn:
                owns = await conn.fetchval("SELECT pg_try_advisory_lock($1::bigint)", key, timeout=db_timeout)
                if owns:
                    reported_wait = False
                    log.info("Telegram polling lease acquired")
                    try:
                        if await _hold(conn, start, stop, watchdog_interval, db_timeout):
                            return
                    finally:
                        if not conn.is_closed():
                            try:
                                await conn.fetchval("SELECT pg_advisory_unlock($1::bigint)", key, timeout=db_timeout)
                            except (asyncpg.PostgresError, asyncpg.InterfaceError, OSError, TimeoutError):
                                # Do not return a possibly locked session to the pool.
                                conn.terminate()
                elif not reported_wait:
                    log.info("Telegram polling waiting for the current replica; HTTP stays available")
                    reported_wait = True
        except (asyncpg.PostgresError, asyncpg.InterfaceError, OSError, TimeoutError):
            if not reported_wait:
                log.warning("Telegram polling waiting for PostgreSQL; HTTP stays available")
                reported_wait = True
        await asyncio.sleep(retry_interval)
