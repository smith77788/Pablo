"""Живая база: `submit` будит сон исполнителя, и операция берётся сразу.

Тот же путь, что в проде: настоящий `operation_bus.submit`, настоящий SQL
отбора `_process_pending`, настоящая аренда исполнителя. Подменён только
запуск самой операции (`_run_op_task_guarded`), так что ни Telegram, ни
другой внешний вызов невозможен. Почему это важно — в
tests/test_new_operation_starts_without_waiting_for_poll.py.
"""
from __future__ import annotations

import asyncio
import os
import time
from urllib.parse import urlsplit

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN")
pytestmark = pytest.mark.skipif(not DSN, reason="нужен живой Postgres: INFRAGRAM_TEST_DSN")
OWNER = 68121400


def test_submitted_operation_is_claimed_during_the_poll_sleep(monkeypatch):
    import asyncpg

    from services import operation_bus as bus
    from services import op_worker as worker
    from services import shared_sessions

    host = urlsplit(DSN).hostname
    assert host in {None, "", "127.0.0.1", "localhost", "::1"}

    async def no_refresh(_pool):
        return None

    monkeypatch.setattr(shared_sessions, "refresh_from_db", no_refresh)
    monkeypatch.setattr(worker, "_shutting_down", False)
    monkeypatch.setattr(worker, "_active_op_ids", set())
    monkeypatch.setattr(worker, "_active_op_tasks", set())
    monkeypatch.setattr(worker, "_active_lock", asyncio.Lock())
    monkeypatch.setattr(worker, "_op_started_mono", {})
    started: dict[int, float] = {}

    async def observe(_pool, _bot, row):
        started[int(row["id"])] = time.monotonic()
        worker._active_op_ids.discard(row["id"])

    monkeypatch.setattr(worker, "_run_op_task_guarded", observe)

    async def go():
        async with asyncpg.create_pool(DSN, min_size=2, max_size=4) as pool:
            # Чужие pending вытесняют свежую строку из окна отбора (CLAUDE.md).
            await pool.execute(
                "UPDATE operation_queue SET status='cancelled' "
                "WHERE status IN ('pending','running') AND owner_id >= 990000")
            await pool.execute("DELETE FROM executor_lease")
            await pool.execute(
                "INSERT INTO platform_users(user_id) VALUES($1) ON CONFLICT DO NOTHING", OWNER)
            try:
                assert await worker._rguard.acquire_executor_lease(pool, worker._WORKER_ID)
                nap = asyncio.get_running_loop().create_task(
                    worker._nap_with_pickup(pool, None, 3.0, "all", asyncio.Lock()))
                await asyncio.sleep(0.2)          # исполнитель уже спит
                t = time.monotonic()
                op_id = await bus.submit(
                    pool, OWNER, "check_accounts_health",
                    {"account_ids": [], "probe": "wake"},
                    bypass_plan_check=True, dedup_window_sec=0)
                for _ in range(100):
                    if op_id in started:
                        break
                    await asyncio.sleep(0.02)
                assert op_id in started, (
                    "операция не взята во время сна: исполнитель ждёт конца интервала")
                assert started[op_id] - t < 1.5
                assert not nap.done(), "после разбора исполнитель обязан доспать интервал"

                # Отложенная операция сон НЕ прерывает: брать её раньше срока нельзя.
                await nap
                nap2 = asyncio.get_running_loop().create_task(
                    worker._nap_with_pickup(pool, None, 1.0, "all", asyncio.Lock()))
                await asyncio.sleep(0.1)
                n = len(started)
                await bus.submit(
                    pool, OWNER, "check_accounts_health",
                    {"account_ids": [], "probe": "later"},
                    scheduled_for="2099-01-01T00:00:00+00:00",
                    bypass_plan_check=True, dedup_window_sec=0)
                await nap2
                assert len(started) == n
            finally:
                await pool.execute("DELETE FROM operation_queue WHERE owner_id=$1", OWNER)
                await pool.execute(
                    "DELETE FROM executor_lease WHERE worker_id=$1", worker._WORKER_ID)

    asyncio.run(go())
