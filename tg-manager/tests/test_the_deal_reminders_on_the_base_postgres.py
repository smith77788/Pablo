"""Напоминания по сделкам — на НАСТОЯЩЕМ Postgres: выборка, перенос, снятие.

Проверяется то, чего заглушка не покажет: чужая сделка не читается и не
меняется, перенос считается от СЕЙЧАС (а не от прошедшего срока), снятие
убирает и текст.
"""
from __future__ import annotations

import asyncio
import datetime as _dt
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(
    not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")

_OWNER, _OTHER = 990_557_301, 990_557_302


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


async def _pool():
    import asyncpg
    pool = await asyncpg.create_pool(DSN, min_size=1, max_size=3)
    await pool.execute("DELETE FROM crm_deals WHERE owner_id = ANY($1::bigint[])",
                       [_OWNER, _OTHER])
    return pool


async def _deal(pool, owner, title, *, days_from_now, text="позвонить"):
    return await pool.fetchval(
        "INSERT INTO crm_deals(owner_id, title, next_reminder_at, "
        " next_reminder_text) VALUES($1,$2, NOW() + ($3 * INTERVAL '1 day'), $4) "
        "RETURNING id", owner, title, days_from_now, text)


def test_выборка_берёт_своё_и_отмечает_просроченное():
    from services import crm_reminder_actions as ra

    async def body():
        pool = await _pool()
        try:
            late = await _deal(pool, _OWNER, "Просроченная", days_from_now=-3)
            soon = await _deal(pool, _OWNER, "Ближайшая", days_from_now=2)
            await _deal(pool, _OWNER, "Без срока", days_from_now=5)
            await pool.execute(
                "UPDATE crm_deals SET next_reminder_at=NULL WHERE title='Без срока'")
            await _deal(pool, _OTHER, "Чужая", days_from_now=-1)
            rows = await ra.deals_due(pool, _OWNER)
            ids = [r["id"] for r in rows]
            assert ids == [late, soon], "порядок не от самого старого срока"
            assert rows[0]["overdue"] is True
            assert rows[1]["overdue"] is False
            assert "Чужая" not in [r["title"] for r in rows]
        finally:
            await pool.execute("DELETE FROM crm_deals WHERE owner_id = ANY($1::bigint[])",
                               [_OWNER, _OTHER])
            await pool.close()

    _run(body())


def test_перенос_считается_от_сейчас_а_не_от_прошедшего_срока():
    from services import crm_reminder_actions as ra

    async def body():
        pool = await _pool()
        try:
            did = await _deal(pool, _OWNER, "Просроченная", days_from_now=-10)
            due = await ra.snooze(pool, _OWNER, "d", did, 1)
            assert due is not None
            now = _dt.datetime.now(_dt.timezone.utc)
            # «Завтра» по десятидневной просрочке обязано быть в будущем.
            assert due > now, "перенос приземлился в прошлое"
            assert due < now + _dt.timedelta(days=2)
            # Чужими руками — ничего.
            assert await ra.snooze(pool, _OTHER, "d", did, 1) is None
        finally:
            await pool.execute("DELETE FROM crm_deals WHERE owner_id = ANY($1::bigint[])",
                               [_OWNER, _OTHER])
            await pool.close()

    _run(body())


def test_снятие_убирает_и_текст_и_чужое_не_трогает():
    from services import crm_reminder_actions as ra

    async def body():
        pool = await _pool()
        try:
            did = await _deal(pool, _OWNER, "Моя", days_from_now=1)
            assert await ra.clear(pool, _OTHER, "d", did) is False
            assert await ra.clear(pool, _OWNER, "d", did) is True
            row = await pool.fetchrow(
                "SELECT next_reminder_at, next_reminder_text FROM crm_deals WHERE id=$1",
                did)
            assert row["next_reminder_at"] is None
            assert row["next_reminder_text"] is None
            # Второй раз снимать нечего — и это не успех.
            assert await ra.clear(pool, _OWNER, "d", did) is False
            assert await ra.deals_due(pool, _OWNER) == []
        finally:
            await pool.execute("DELETE FROM crm_deals WHERE owner_id = ANY($1::bigint[])",
                               [_OWNER, _OTHER])
            await pool.close()

    _run(body())
