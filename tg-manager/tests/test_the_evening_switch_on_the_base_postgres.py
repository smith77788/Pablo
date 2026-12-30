"""Выключатель итога дня — на НАСТОЯЩЕМ Postgres.

База отвечает на то, чего заглушка не покажет: выключение и возврат пишутся
в одну строку владельца (upsert, не дубль), возврат действительно снимает
флаг, и выборка рассылки (`_DUE`) выключенного владельца пропускает, а
вернувшегося — снова берёт.
"""
from __future__ import annotations

import asyncio
import os
from datetime import date

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(
    not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")

_ME = 990_558_601
_BOT = 778_890_601


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


async def _pool():
    import asyncpg
    pool = await asyncpg.create_pool(DSN, min_size=1, max_size=3)
    await _clean(pool)
    return pool


async def _clean(pool):
    await pool.execute("DELETE FROM sales_evening WHERE owner_id=$1", _ME)
    await pool.execute("DELETE FROM bot_sales_personas WHERE owner_id=$1", _ME)


def test_выключение_и_возврат_пишут_одну_строку():
    from services import sales_evening as se

    async def body():
        pool = await _pool()
        try:
            await se.mute(pool, _ME)
            await se.mute(pool, _ME)
            rows = await pool.fetchval(
                "SELECT COUNT(*) FROM sales_evening WHERE owner_id=$1", _ME)
            assert rows == 1, "строка владельца одна, повтор её не плодит"
            assert (await se.state(pool, _ME))["muted"] is True
            await se.unmute(pool, _ME)
            assert (await se.state(pool, _ME))["muted"] is False
            assert await pool.fetchval(
                "SELECT COUNT(*) FROM sales_evening WHERE owner_id=$1", _ME) == 1
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_состояние_без_строки_не_считается_выключенным():
    from services import sales_evening as se

    async def body():
        pool = await _pool()
        try:
            st = await se.state(pool, _ME)
            assert st["muted"] is False
            assert st["sent_on"] is None
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_выборка_рассылки_пропускает_выключенного_и_берёт_вернувшегося():
    from services import sales_evening as se

    async def body():
        pool = await _pool()
        try:
            await pool.execute(
                "INSERT INTO bot_sales_personas(owner_id, bot_id, name, is_active) "
                "VALUES($1,$2,'Продавец',TRUE)", _ME, _BOT)
            await se.mute(pool, _ME)
            picked = await pool.fetch(se._DUE, date(2026, 12, 30), 200)
            assert _ME not in [r["owner_id"] for r in picked]
            await se.unmute(pool, _ME)
            picked = await pool.fetch(se._DUE, date(2026, 12, 30), 200)
            assert _ME in [r["owner_id"] for r in picked]
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_возврат_не_теряет_дату_последней_отправки():
    from services import sales_evening as se

    async def body():
        pool = await _pool()
        try:
            await pool.execute(
                "INSERT INTO sales_evening(owner_id, sent_on, muted) "
                "VALUES($1,$2,TRUE)", _ME, date(2026, 12, 29))
            await se.unmute(pool, _ME)
            st = await se.state(pool, _ME)
            assert st["muted"] is False
            assert st["sent_on"] == "2026-12-29"
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())
