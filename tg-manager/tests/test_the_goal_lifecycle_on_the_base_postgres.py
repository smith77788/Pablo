"""Жизненный цикл цели — на НАСТОЯЩЕМ Postgres: закрытие, отзыв, чужая цель.

Заглушка не покажет главного: `update_intent_status` и `save_intent_feedback`
о чужой строке МОЛЧАТ (ни ошибки, ни признака) — значит владельца обязана
сверять сама ручка, и это проверяется здесь на живых строках.
"""
from __future__ import annotations

import asyncio
import json
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(
    not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")

_ME, _OTHER = 990_558_101, 990_558_102


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


async def _pool():
    import asyncpg
    pool = await asyncpg.create_pool(DSN, min_size=1, max_size=3)
    await pool.execute("DELETE FROM intents WHERE owner_id = ANY($1::bigint[])",
                       [_ME, _OTHER])
    return pool


async def _intent(pool, owner):
    from database import db
    return await db.create_intent(
        pool, owner, "growth", "вырастить канал",
        {"action": "navigate", "steps": ["шаг"]}, "balanced",
        {"duration_minutes": 10, "go": True})


def test_цель_закрывается_и_помечается_временем():
    from database import db

    async def body():
        pool = await _pool()
        try:
            iid = await _intent(pool, _ME)
            await db.update_intent_status(pool, iid, _ME, "cancelled")
            row = await db.get_intent(pool, iid, _ME)
            assert row["status"] == "cancelled"
            assert row["completed_at"] is not None
        finally:
            await pool.close()

    _run(body())


def test_чужую_цель_не_закрыть_и_база_об_этом_молчит():
    from database import db

    async def body():
        pool = await _pool()
        try:
            iid = await _intent(pool, _OTHER)
            # Ошибки не будет — ровно поэтому ручка обязана сверять владельца.
            await db.update_intent_status(pool, iid, _ME, "cancelled")
            row = await db.get_intent(pool, iid, _OTHER)
            assert row["status"] != "cancelled"
            assert await db.get_intent(pool, iid, _ME) is None
        finally:
            await pool.close()

    _run(body())


def test_отзыв_ложится_рядом_с_целью_и_закрывает_её():
    from database import db

    async def body():
        pool = await _pool()
        try:
            iid = await _intent(pool, _ME)
            await db.save_intent_feedback(pool, iid, _ME,
                                          {"helpful": True, "note": "сработало"})
            row = await db.get_intent(pool, iid, _ME)
            assert row["status"] == "completed"
            fb = row["feedback"]
            if isinstance(fb, str):
                fb = json.loads(fb)
            assert fb["helpful"] is True
            assert fb["note"] == "сработало"
        finally:
            await pool.close()

    _run(body())


def test_ворота_считаются_по_плану_и_прогнозу():
    from services import autonomous_engine as ae

    plan_bad = {"autonomous": {"risk_plan": {"go": False, "blockers": ["нет аккаунтов"]}}}
    gate = ae.execution_gate(plan_bad, {"go": True})
    assert gate["go"] is False
    assert gate["blockers"] == ["нет аккаунтов"]

    plan_ok = {"autonomous": {"risk_plan": {"go": True}}}
    assert ae.execution_gate(plan_ok, {"go": True})["go"] is True
    # Прогноз, который сам говорит «нет», закрывает ворота даже при чистом плане.
    assert ae.execution_gate(plan_ok, {"go": False})["go"] is False
