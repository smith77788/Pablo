"""Остановка процесса возвращает в очередь только СВОИ операции.

Дефект: `op_worker.shutdown` возвращал в 'pending' операции по списку id из
памяти процесса (`_active_op_ids`) запросом `WHERE id = ANY($1) AND
status='running'` — без хозяина. Если пульс процесса успел истечь (застой
цикла событий, сеть до базы) и операцию уже перехватил другой исполнитель,
остановка забирала у него ЖИВУЮ операцию: строка уходила в 'pending', её
брал третий процесс, и одни и те же цели обрабатывались двумя исполнителями
одновременно. Все остальные пути исхода операции фехтуются по
`(claimed_by, started_at)`; этот был единственным без хозяина.

Плюс возврат оставлял в `claimed_by` id уже мёртвого процесса.

Нужен живой Postgres (INFRAGRAM_TEST_DSN).
"""
from __future__ import annotations

import asyncio
import glob
import os
import re

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(
    not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")

OWNER = 993401
_LOOP: "asyncio.AbstractEventLoop | None" = None


def _run(coro):
    global _LOOP
    if _LOOP is None or _LOOP.is_closed():
        _LOOP = asyncio.new_event_loop()
        asyncio.set_event_loop(_LOOP)
    return _LOOP.run_until_complete(coro)


@pytest.fixture(scope="module")
def pool():
    import asyncpg

    async def _boot():
        conn = await asyncpg.connect(DSN)
        for f in ["schema.sql"] + sorted(
                glob.glob("schema_v*.sql"),
                key=lambda p: int(re.search(r"schema_v(\d+)", p).group(1))):
            try:
                await conn.execute(open(f, encoding="utf-8").read())
            except Exception:
                pass          # схемы идемпотентны
        await conn.close()
        return await asyncpg.create_pool(DSN, min_size=1, max_size=4)

    try:
        p = _run(_boot())
    except Exception as exc:
        pytest.skip(f"Postgres по INFRAGRAM_TEST_DSN недоступен: {str(exc)[:120]}")
    yield p
    _run(p.execute("DELETE FROM operation_queue WHERE owner_id=$1", OWNER))
    _run(p.close())


async def _running(pool, claimed_by: str) -> int:
    return await pool.fetchval(
        "INSERT INTO operation_queue(owner_id, op_type, params, status, started_at, "
        "claimed_by, total_items, done_items) "
        "VALUES($1,'mass_publish','{}'::jsonb,'running',now(),$2,10,3) RETURNING id",
        OWNER, claimed_by)


def test_shutdown_leaves_an_operation_taken_over_by_another_worker(pool):
    from services import op_worker as ow

    async def scenario():
        await pool.execute("DELETE FROM operation_queue WHERE owner_id=$1", OWNER)
        mine = await _running(pool, ow._WORKER_ID)
        stolen = await _running(pool, "other-worker:alive")
        async with ow._active_lock:
            ow._active_op_ids.clear()
            # Процесс всё ещё считает обе операции своими: перехват второй
            # он заметил бы только на следующем обходе сторожа.
            ow._active_op_ids.update({mine, stolen})
        try:
            result = await ow.shutdown(pool, grace_s=0.0)
        finally:
            async with ow._active_lock:
                ow._active_op_ids.clear()
            ow._shutting_down = False
        rows = {r["id"]: r for r in await pool.fetch(
            "SELECT id, status, claimed_by, started_at FROM operation_queue "
            "WHERE id = ANY($1::bigint[])", [mine, stolen])}
        return result, rows[mine], rows[stolen]

    result, mine, stolen = _run(scenario())
    assert stolen["status"] == "running" and stolen["claimed_by"] == "other-worker:alive", (
        "остановка вернула в очередь операцию, которую исполняет другой процесс: "
        "её возьмёт третий, и цели обработаются дважды")
    assert mine["status"] == "pending" and mine["started_at"] is None
    assert mine["claimed_by"] is None, "в claimed_by остался id остановленного процесса"
    assert result["requeued"] == 1
