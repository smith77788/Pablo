"""Квитанции командной шины в живой базе (`action_receipts`, schema_v440).

Проверяется то, что заглушка не покажет: атомарный режим фиксирует изменение и
квитанцию одной транзакцией (обрыв не оставляет ни того, ни другого), а
параллельные повторы с одним номером запроса исполняют команду ровно один раз.
"""
from __future__ import annotations

import asyncio
import os
import uuid

import pytest

from core.commands import CommandBus, CommandContext, CommandSpec, PgReceiptStore, ReceiptStatus

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")

OWNER = 994401


async def _pool():
    import asyncpg

    pool = await asyncpg.create_pool(DSN, min_size=1, max_size=6)
    await pool.execute(open(os.path.join(os.path.dirname(__file__), "..",
                                         "schema_v440_action_receipts.sql")).read())
    await pool.execute("CREATE TABLE IF NOT EXISTS _bus_probe(owner_id BIGINT, v INT)")
    await pool.execute("DELETE FROM action_receipts WHERE owner_id=$1", OWNER)
    await pool.execute("DELETE FROM _bus_probe WHERE owner_id=$1", OWNER)
    return pool


async def test_atomic_change_and_receipt_commit_together():
    pool = await _pool()
    try:
        fail = {"on": True}

        async def exe(ctx, data, conn):
            await conn.execute("INSERT INTO _bus_probe VALUES($1,$2)", ctx.owner_id, data["v"])
            if fail["on"]:
                raise RuntimeError("обрыв после записи")
            return {"v": data["v"]}

        bus = CommandBus(PgReceiptStore(pool))
        bus.register(CommandSpec("probe.write", exe, atomic=True))
        key = str(uuid.uuid4())
        ctx = CommandContext(owner_id=OWNER)
        r1 = await bus.dispatch("probe.write", {"v": 1, "request_id": key}, ctx)
        assert r1.status is ReceiptStatus.FAILED
        assert await pool.fetchval("SELECT count(*) FROM _bus_probe WHERE owner_id=$1", OWNER) == 0
        assert await pool.fetchval("SELECT count(*) FROM action_receipts WHERE owner_id=$1", OWNER) == 0

        fail["on"] = False
        r2 = await bus.dispatch("probe.write", {"v": 1, "request_id": key}, ctx)
        r3 = await bus.dispatch("probe.write", {"v": 1, "request_id": key}, ctx)
        assert r2.status is ReceiptStatus.DONE and r3.status is ReceiptStatus.REPLAYED
        assert r3.result == {"v": 1}
        assert await pool.fetchval("SELECT count(*) FROM _bus_probe WHERE owner_id=$1", OWNER) == 1
    finally:
        await pool.close()


async def test_parallel_retries_execute_once():
    pool = await _pool()
    try:
        calls = []

        async def exe(ctx, data, conn):
            calls.append(1)
            await asyncio.sleep(0.05)
            return {"op_id": 42}

        bus = CommandBus(PgReceiptStore(pool))
        bus.register(CommandSpec("probe.send", exe))
        key = str(uuid.uuid4())
        ctx = CommandContext(owner_id=OWNER)
        rs = await asyncio.gather(*[
            bus.dispatch("probe.send", {"x": 1, "request_id": key}, ctx) for _ in range(5)])
        assert len(calls) == 1
        statuses = sorted(r.status.value for r in rs)
        # Один исполнил; остальные либо увидели «ещё выполняется», либо повтор.
        assert statuses.count("done") == 1
        assert all(s in ("done", "replayed", "rejected") for s in statuses)
        again = await bus.dispatch("probe.send", {"x": 1, "request_id": key}, ctx)
        assert again.status is ReceiptStatus.REPLAYED and again.op_id == 42
        assert await pool.fetchval(
            "SELECT op_id FROM action_receipts WHERE owner_id=$1 AND request_id=$2",
            OWNER, uuid.UUID(key)) == 42
    finally:
        await pool.close()
