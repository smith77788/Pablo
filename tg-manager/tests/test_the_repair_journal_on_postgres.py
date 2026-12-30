"""Журнал самопочинок на НАСТОЯЩЕМ Postgres: JSONB-подробности дают имя.

Что `details` приходит из базы как JSONB (а не как строка) и что имя из него
достаётся, проверяется только на живых строках. ДАННЫЕ СИНТЕТИЧЕСКИЕ.
"""
from __future__ import annotations

import asyncio
import json
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(
    not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")

_ME = 990_997_501
_OTHER = 990_997_502


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


async def _pool():
    import asyncpg
    pool = await asyncpg.create_pool(DSN, min_size=1, max_size=3)
    await _clean(pool)
    return pool


async def _clean(pool):
    await pool.execute(
        "DELETE FROM recovery_events WHERE owner_id = ANY($1::bigint[])",
        [_ME, _OTHER])


async def _event(pool, owner, *, action, kind="operation", details=None,
                 target_id=None):
    await pool.execute(
        "INSERT INTO recovery_events(owner_id, recovery_type, target_type,"
        " target_id, trigger, action, status, severity, details, outcome)"
        " VALUES($1,$2,'operation',$3,'manual',$4,'observed','warning',"
        "        $5::jsonb,'{}'::jsonb)",
        owner, kind, target_id, action,
        json.dumps(details or {}, ensure_ascii=False))


async def _rows(pool, owner):
    return await pool.fetch(
        "SELECT id, recovery_type, target_type, target_id, trigger, action,"
        "       status, severity, created_at, completed_at, details"
        "  FROM recovery_events WHERE owner_id=$1"
        " ORDER BY created_at DESC, id DESC LIMIT 20", owner)


def test_imya_dostaetsya_iz_zhivogo_jsonb():
    async def body():
        from services import recovery_engine as rec
        pool = await _pool()
        try:
            await _event(pool, _ME, action="resume",
                         details={"label": "Рассылка Синтетик"})
            row = dict((await _rows(pool, _ME))[0])
            assert rec.about(row) == "Рассылка Синтетик"
            assert rec.action_ru(row["action"]) == "снято с паузы"
            assert rec.type_ru(row["recovery_type"]) == "операция"
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_bez_imeni_ostaetsya_nomer():
    async def body():
        from services import recovery_engine as rec
        pool = await _pool()
        try:
            await _event(pool, _ME, action="fail", target_id=7777,
                         details={"stuck_minutes": 30})
            row = dict((await _rows(pool, _ME))[0])
            assert rec.about(row) == "№7777"
            assert rec.action_ru(row["action"]) == "помечено неудачей"
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_chuzhie_pochinki_ne_chitayutsya():
    async def body():
        pool = await _pool()
        try:
            await _event(pool, _OTHER, action="resume", details={"label": "Чужое"})
            assert not await _rows(pool, _ME)
            assert await _rows(pool, _OTHER)
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())
