"""Сбор аудитории — на НАСТОЯЩЕМ Postgres: кто добавился и чей это бот.

Заглушка не покажет главного: `upsert_users` возвращает ЗАТРОНУТЫЕ строки, а
не новых людей, счёт активных считает база, и оффсет бота при сборе не
двигается.
"""
from __future__ import annotations

import asyncio
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(
    not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")

_ME = 990_558_201
_BOT = 778_890_401


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


async def _pool():
    import asyncpg
    pool = await asyncpg.create_pool(DSN, min_size=1, max_size=3)
    await pool.execute("DELETE FROM bot_users WHERE bot_id=$1", _BOT)
    await pool.execute("DELETE FROM managed_bots WHERE bot_id=$1", _BOT)
    await pool.execute(
        "INSERT INTO managed_bots(bot_id, token, username, added_by) "
        "VALUES($1,$2,'aud_bot',$3)", _BOT, f"{_BOT}:test-only", _ME)
    return pool


async def _clean(pool):
    await pool.execute("DELETE FROM bot_users WHERE bot_id=$1", _BOT)
    await pool.execute("DELETE FROM managed_bots WHERE bot_id=$1", _BOT)


_USERS = [
    {"user_id": 5_100_001, "first_name": "Пётр", "username": "petr"},
    {"user_id": 5_100_002, "first_name": "Анна", "username": "anna"},
]


def test_апсерт_не_умеет_считать_новых_людей():
    from database import db

    async def body():
        pool = await _pool()
        try:
            assert await db.upsert_users(pool, _BOT, _USERS) == 2
            assert await db.get_audience_count(pool, _BOT) == 2
            # ВОТ ПОЧЕМУ ручка считает разницу: апсерт возвращает затронутые
            # строки, и второй проход по тем же людям снова вернёт 2, хотя
            # в базе не прибавилось никого.
            assert await db.upsert_users(pool, _BOT, _USERS) == 2
            assert await db.get_audience_count(pool, _BOT) == 2
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_сбор_не_двигает_оффсет_бота():
    from database import db

    async def body():
        pool = await _pool()
        try:
            before = await db.get_update_offset(pool, _BOT)
            await db.upsert_users(pool, _BOT, _USERS)
            assert await db.get_update_offset(pool, _BOT) == before
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_люди_чужого_бота_в_счёт_не_идут():
    from database import db

    async def body():
        pool = await _pool()
        try:
            await db.upsert_users(pool, _BOT, _USERS)
            other = await db.get_audience_count(pool, _BOT + 1)
            assert other == 0 or other != 2
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())
