"""Запросы пульта в чате на живой базе: Postgres их принимает и они делают то, что обещают.

Заглушка пула SQL не исполняет, поэтому здесь отдельно проверяется, что
счётчики, списки, действия владельца и свои цели пульта работают на настоящей
схеме, и что чужую операцию ни одно действие не трогает.
Нужен живой Postgres (рецепт — в CLAUDE.md, раздел «Схемные проверки»).
"""
from __future__ import annotations

import asyncio
import os
from datetime import datetime, timedelta, timezone

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")

OWNER, STRANGER = 993971, 993972


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


async def _pool():
    import asyncpg
    pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
    await pool.execute("DELETE FROM operation_queue WHERE owner_id = ANY($1::bigint[])", [OWNER, STRANGER])
    await pool.execute("DELETE FROM managed_channels WHERE owner_id=$1", OWNER)
    return pool


async def _op(pool, owner, status, **kw):
    cols = {"owner_id": owner, "op_type": "bulk_join", "status": status, "params": "{}",
            "label": "Проба", "total_items": 10, "done_items": 3, **kw}
    names = ", ".join(cols)
    marks = ", ".join(f"${i}" for i in range(1, len(cols) + 1))
    return await pool.fetchval(f"INSERT INTO operation_queue ({names}) VALUES ({marks}) RETURNING id",
                               *cols.values())


def test_panel_reads_and_controls_on_a_real_schema():
    from bot.handlers import inline_panel as panel
    from services import chat_quick_launch as quick
    from services import op_owner_controls as controls

    async def go():
        pool = await _pool()
        try:
            pending = await _op(
                pool, OWNER, "pending", scheduled_for=datetime.now(timezone.utc) + timedelta(minutes=5)
            )
            waiting = await _op(pool, OWNER, "waiting_approval", requires_approval=True)
            running = await _op(pool, OWNER, "running")
            foreign = await _op(pool, STRANGER, "pending")

            counts = await panel.read_counts(pool, OWNER)
            assert (counts["running"], counts["waiting"], counts["attention"]) == (1, 1, 1)
            assert [r["id"] for r in await panel.read_ops(pool, OWNER, "attention")] == [waiting]
            assert (await panel.read_op(pool, OWNER, foreign)) is None

            assert (await controls.pause(pool, pending, OWNER))[0]
            assert await pool.fetchval("SELECT status FROM operation_queue WHERE id=$1", pending) == "paused"
            assert (await controls.resume(pool, pending, OWNER))[0]
            assert (await controls.run_now(pool, pending, OWNER))[0]
            assert (await controls.pause(pool, running, OWNER))[0]
            assert await pool.fetchval("SELECT pause_requested FROM operation_queue WHERE id=$1", running)
            assert (await controls.approve(pool, waiting, OWNER))[0]
            row = await pool.fetchrow("SELECT status, approved_by FROM operation_queue WHERE id=$1", waiting)
            assert (row["status"], row["approved_by"]) == ("pending", OWNER)
            assert (await controls.pause_all(pool, OWNER))[0]
            assert (await controls.resume_all(pool, OWNER))[0]

            for fn in (controls.pause, controls.resume, controls.run_now, controls.approve):
                ok, _ = await fn(pool, foreign, OWNER)
                assert not ok
            assert await pool.fetchval("SELECT status FROM operation_queue WHERE id=$1", foreign) == "pending"

            await pool.execute(
                "INSERT INTO managed_channels(owner_id, acc_id, channel_id, title, username) "
                "VALUES ($1, 1, 1234567890, 'Мой канал', 'my_test_chan')", OWNER)
            assert [t.ref for t in await quick.own_targets(pool, OWNER)] == ["@my_test_chan"]
            assert await quick.pick_accounts(pool, OWNER, 5) == []

            class NoBot:
                async def get_chat(self, chat_id):
                    raise RuntimeError("chat not found")

            target = await quick.resolve_chat(NoBot(), pool, OWNER, 1234567890)
            assert target.ref == "@my_test_chan" and target.name == "Мой канал"
        finally:
            await pool.execute("DELETE FROM operation_queue WHERE owner_id = ANY($1::bigint[])",
                               [OWNER, STRANGER])
            await pool.execute("DELETE FROM managed_channels WHERE owner_id=$1", OWNER)
            await pool.close()

    _run(go())


def test_account_picker_returns_only_the_authenticated_owners_current_fleet():
    from urllib.parse import urlsplit
    from uuid import uuid4

    import asyncpg

    from services import chat_quick_launch as quick

    assert urlsplit(DSN).hostname in {"127.0.0.1", "localhost", "::1"}

    async def go():
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=1)
        try:
            async with pool.acquire() as conn:
                tx = conn.transaction()
                await tx.start()
                try:
                    suffix = uuid4().hex
                    first = 100_000_000 + int(suffix[:8], 16)
                    second = first + 1
                    ids = []
                    for uid in (first, first, second):
                        ids.append(await conn.fetchval(
                            "INSERT INTO tg_accounts(owner_id,phone,session_str,is_active) "
                            "VALUES($1,$2,'fixture-session',TRUE) RETURNING id",
                            uid, f"fixture-{suffix}-{len(ids)}"))
                    assert set(await quick.pick_accounts(conn, first, 100)) == set(ids[:2])
                    assert await quick.pick_accounts(conn, second, 100) == [ids[2]]
                    await conn.execute("UPDATE tg_accounts SET owner_id=$1 WHERE id=$2", second, ids[0])
                    assert await quick.pick_accounts(conn, first, 100) == [ids[1]]
                finally:
                    await tx.rollback()
        finally:
            await pool.close()

    _run(go())
