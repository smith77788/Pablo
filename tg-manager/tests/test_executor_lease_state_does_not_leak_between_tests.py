"""Отставка аренды исполнителя в одном тесте не мешает следующему.

Первый тест делает то же, что `op_worker.shutdown`: отпускает аренду с
`retire=True`. Второй (pytest идёт по файлу сверху вниз) поднимает аренду тем
же worker_id и должен её получить — так же, как новый процесс после деплоя.
Без сброса в conftest второй получал отказ без единого запроса к базе.
"""
from __future__ import annotations

import asyncio

from services import replica_guard as rg

WORKER = "lease-leak-check"


class _Pool:
    def __init__(self):
        self.queries: list[str] = []

    async def execute(self, query, *args):
        self.queries.append(query)
        return "UPDATE 1"

    async def fetchrow(self, query, *args):
        self.queries.append(query)
        return {"worker_id": args[0]} if "INSERT INTO executor_lease" in query else None


def test_shutdown_retires_the_lease_for_this_process():
    pool = _Pool()
    asyncio.run(rg.release_executor_lease(pool, WORKER, retire=True))
    assert rg._local_lease_windows[WORKER].closing
    assert asyncio.run(rg.acquire_executor_lease(pool, WORKER)) is False


def test_the_next_test_starts_with_a_fresh_lease_state():
    assert WORKER not in rg._local_lease_windows
    pool = _Pool()
    assert asyncio.run(rg.acquire_executor_lease(pool, WORKER)) is True
    assert any("INSERT INTO executor_lease" in q for q in pool.queries)
