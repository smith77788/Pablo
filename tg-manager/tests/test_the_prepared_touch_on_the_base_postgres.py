"""Готовые касания одного владельца — на НАСТОЯЩЕМ Postgres.

Заглушка не покажет главного: в выборку владельца не попадает чужой
разговор, закрытый разговор и тот, где касания выключены.
"""
from __future__ import annotations

import asyncio
import json
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(
    not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")

_ME, _OTHER = 990_557_901, 990_557_902
_BOT, _BOT2 = 778_890_201, 778_890_202


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


async def _clean(pool):
    """Прибрать за собой. Обход `second_touch.due` читает ВСЕХ владельцев:
    оставленный диалог 30-часовой давности попадёт в чужой тест и там
    покажется лишней карточкой (урок из docs/HARD_WON_LESSONS.md)."""
    await pool.execute("DELETE FROM bot_sales_dialogs WHERE owner_id = ANY($1::bigint[]) "
                       "OR bot_id = ANY($2::bigint[])", [_ME, _OTHER], [_BOT, _BOT2])
    await pool.execute("DELETE FROM bot_sales_personas WHERE owner_id = ANY($1::bigint[]) "
                       "OR bot_id = ANY($2::bigint[])", [_ME, _OTHER], [_BOT, _BOT2])


async def _pool():
    import asyncpg
    pool = await asyncpg.create_pool(DSN, min_size=1, max_size=3)
    await pool.execute("DELETE FROM bot_sales_dialogs WHERE owner_id = ANY($1::bigint[])",
                       [_ME, _OTHER])
    await pool.execute("DELETE FROM bot_sales_personas WHERE owner_id = ANY($1::bigint[])",
                       [_ME, _OTHER])
    await pool.execute("DELETE FROM bot_sales_dialogs WHERE bot_id = ANY($1::bigint[])",
                       [_BOT, _BOT2])
    await pool.execute("DELETE FROM bot_sales_personas WHERE bot_id = ANY($1::bigint[])",
                       [_BOT, _BOT2])
    return pool


async def _persona(pool, owner, bot_id=_BOT):
    # У точки продаж один активный бот: у второго владельца свой номер.
    return await pool.fetchval(
        "INSERT INTO bot_sales_personas(owner_id, bot_id, name, is_active) "
        "VALUES($1,$2,'Точка',TRUE) RETURNING id", owner, bot_id)


async def _dialog(pool, owner, persona_id, *, chat_id, prefs=None, stage="talk",
                  bot_id=_BOT):
    return await pool.fetchval(
        "INSERT INTO bot_sales_dialogs(bot_id, customer_chat_id, owner_id, persona_id, "
        " stage, msg_count, last_at, history, prefs) "
        "VALUES($1,$2,$3,$4,$5,3, now() - INTERVAL '30 hours', $6::jsonb, $7::jsonb) "
        "RETURNING id", bot_id, chat_id, owner, persona_id, stage,
        json.dumps([{"role": "user", "content": "сколько стоит доставка?"}]),
        json.dumps(prefs or {}))


def test_в_выборку_владельца_попадает_только_его_разговор():
    from services import second_touch as st

    async def body():
        pool = await _pool()
        try:
            mine_p = await _persona(pool, _ME)
            other_p = await _persona(pool, _OTHER, _BOT2)
            mine = await _dialog(pool, _ME, mine_p, chat_id=5001)
            await _dialog(pool, _OTHER, other_p, chat_id=5002, bot_id=_BOT2)
            rows = await st.due_for(pool, _ME, 20)
            assert [r["dialog_id"] for r in rows] == [mine]
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_закрытый_разговор_не_трогаем():
    from services import second_touch as st

    async def body():
        pool = await _pool()
        try:
            p = await _persona(pool, _ME)
            await _dialog(pool, _ME, p, chat_id=5003, stage="closed")
            assert await st.due_for(pool, _ME, 20) == []
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_выключенные_касания_в_выборку_не_идут():
    from services import second_touch as st

    async def body():
        pool = await _pool()
        try:
            p = await _persona(pool, _ME)
            await _dialog(pool, _ME, p, chat_id=5004, prefs={"touches_off": True})
            assert await st.due_for(pool, _ME, 20) == []
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_чужой_разговор_не_отдаётся_по_номеру():
    from services import second_touch as st

    async def body():
        pool = await _pool()
        try:
            p = await _persona(pool, _OTHER, _BOT2)
            alien = await _dialog(pool, _OTHER, p, chat_id=5005, bot_id=_BOT2)
            assert await st.dialog_of(pool, alien, _ME) is None
            assert await st.dialog_of(pool, alien, _OTHER) is not None
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())
