"""Перенос лучшего ответа в образцы — на НАСТОЯЩЕМ Postgres.

Проверяется то, чего не видно на заглушке: образец ложится в
`bot_sales_examples` один раз, повтор отвергается причиной, а чужого
продавца не трогает никто.
"""
from __future__ import annotations

import asyncio
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(
    not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")

_ME = 990_994_001
_OTHER = 990_994_002
_BOT = 7_994_001


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


async def _pool():
    import asyncpg
    pool = await asyncpg.create_pool(DSN, min_size=1, max_size=3)
    await _clean(pool)
    return pool


async def _clean(pool):
    for owner in (_ME, _OTHER):
        await pool.execute(
            "DELETE FROM bot_sales_examples WHERE owner_id=$1", owner)
        await pool.execute(
            "DELETE FROM bot_sales_personas WHERE owner_id=$1", owner)
    await pool.execute("DELETE FROM managed_bots WHERE added_by=$1", _ME)


async def _persona(pool, owner):
    await pool.execute(
        "INSERT INTO managed_bots(bot_id, added_by, token, username, first_name, "
        "is_active) VALUES($1,$2,'synthetic-not-a-token','synthetic_sales',"
        "'Синтетический бот',TRUE) ON CONFLICT (bot_id) DO NOTHING", _BOT, _ME)
    return await pool.fetchval(
        "INSERT INTO bot_sales_personas(owner_id, bot_id, name) "
        "VALUES($1,$2,'Синтетический продавец') RETURNING id", owner, _BOT)


def _pair(persona_id):
    return {"persona_id": persona_id,
            "question": "А дешевле можно? Я видел такой за меньшие деньги",
            "answer": "Могу собрать комплект под вашу задачу: выйдет дешевле "
                      "и с доставкой за наш счёт"}


def test_образец_ложится_один_раз_и_повтор_назван_причиной():
    from services import best_answers as ba

    async def body():
        pool = await _pool()
        try:
            pid = await _persona(pool, _ME)
            pair = _pair(pid)
            assert await ba.refusal(pool, _ME, pair) == ""
            assert await ba.promote(pool, _ME, pair) is True
            n = await pool.fetchval(
                "SELECT COUNT(*) FROM bot_sales_examples WHERE persona_id=$1", pid)
            assert int(n) == 1
            why = await ba.refusal(pool, _ME, pair)
            assert "уже лежит в образцах" in why
            assert await ba.promote(pool, _ME, pair) is False
            assert int(await pool.fetchval(
                "SELECT COUNT(*) FROM bot_sales_examples WHERE persona_id=$1",
                pid)) == 1, "повтор не должен удваивать образец"
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_чужого_продавца_не_тронуть():
    from services import best_answers as ba

    async def body():
        pool = await _pool()
        try:
            alien = await _persona(pool, _OTHER)
            why = await ba.refusal(pool, _ME, _pair(alien))
            assert "Продавец не найден" in why
            assert await ba.promote(pool, _ME, _pair(alien)) is False
            assert int(await pool.fetchval(
                "SELECT COUNT(*) FROM bot_sales_examples WHERE persona_id=$1",
                alien)) == 0
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_слишком_короткая_пара_в_образцы_не_идёт():
    from services import best_answers as ba

    async def body():
        pool = await _pool()
        try:
            pid = await _persona(pool, _ME)
            why = await ba.refusal(pool, _ME, {"persona_id": pid,
                                               "question": "ок", "answer": "да"})
            assert "короткая" in why.lower()
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())
