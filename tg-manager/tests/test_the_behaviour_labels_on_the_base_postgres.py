"""Имена сущностей для баллов — на НАСТОЯЩЕМ Postgres.

Заглушка не покажет главного: имя читается только из хозяйства владельца, а
чужой номер в таблице баллов остаётся без имени, а не подставляет чужое.
"""
from __future__ import annotations

import asyncio
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(
    not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")

_ME, _OTHER = 990_557_801, 990_557_802
_BOT, _ALIEN_BOT = 778_890_101, 778_890_102


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


async def _pool():
    import asyncpg
    pool = await asyncpg.create_pool(DSN, min_size=1, max_size=3)
    await pool.execute("DELETE FROM managed_bots WHERE bot_id = ANY($1::bigint[])",
                       [_BOT, _ALIEN_BOT])
    return pool


async def _bot(pool, bot_id, owner, username):
    await pool.execute(
        "INSERT INTO managed_bots(bot_id, token, username, added_by) "
        "VALUES($1,$2,$3,$4)", bot_id, f"{bot_id}:test-only", username, owner)


def test_своё_имя_читается():
    from services import behavioral_engine as be

    async def body():
        pool = await _pool()
        try:
            await _bot(pool, _BOT, _ME, "shop_bot")
            names = await be.label_entities(pool, _ME, [("bot", _BOT)])
            assert names[("bot", _BOT)] == "@shop_bot"
        finally:
            await pool.close()

    _run(body())


def test_чужое_имя_не_подставляется():
    from services import behavioral_engine as be

    async def body():
        pool = await _pool()
        try:
            await _bot(pool, _ALIEN_BOT, _OTHER, "alien_bot")
            names = await be.label_entities(pool, _ME, [("bot", _ALIEN_BOT)])
            assert ("bot", _ALIEN_BOT) not in names
        finally:
            await pool.close()

    _run(body())


def test_неизвестный_тип_не_ломает_выборку():
    from services import behavioral_engine as be

    async def body():
        pool = await _pool()
        try:
            names = await be.label_entities(pool, _ME, [("menu", 7), ("bot", _BOT)])
            assert ("menu", 7) not in names
        finally:
            await pool.close()

    _run(body())
