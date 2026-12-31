"""Уборка за удалённым аккаунтом — на живом Postgres.

ДАННЫЕ СИНТЕТИЧЕСКИЕ: сессии выдуманы. Замыслы 2, 7, 8.
"""
from __future__ import annotations

import asyncio
import json
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(not DSN, reason="нужен живой Postgres")

_OWNER = 990_998_941
_ALIEN = 990_998_942


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def test_zhivoe_ostanavlivaetsya_chuzhoe_ne_tronuto():
    import asyncpg

    from services import account_teardown as td

    async def go():
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        try:
            for owner in (_OWNER, _ALIEN):
                await pool.execute("DELETE FROM keyword_watchers WHERE owner_id=$1", owner)
                await pool.execute("DELETE FROM account_warmup_plans WHERE owner_id=$1", owner)
                await pool.execute("DELETE FROM persona_profiles WHERE owner_id=$1", owner)
                await pool.execute("DELETE FROM tg_accounts WHERE owner_id=$1", owner)
            acc = await pool.fetchval(
                "INSERT INTO tg_accounts(owner_id, phone, session_str, is_active) "
                "VALUES($1,'+380000001','synthetic-not-a-session',TRUE) RETURNING id", _OWNER)
            other = await pool.fetchval(
                "INSERT INTO tg_accounts(owner_id, phone, session_str, is_active) "
                "VALUES($1,'+380000002','synthetic-not-a-session',TRUE) RETURNING id", _OWNER)
            # Живое на удаляемом аккаунте.
            await pool.execute(
                "INSERT INTO keyword_watchers(owner_id, account_id, chat_ref, keywords, status) "
                "VALUES($1,$2,'@chat',$3::jsonb,'active')", _OWNER, acc, json.dumps(["цена"]))
            await pool.execute(
                "INSERT INTO account_warmup_plans(owner_id, account_id, status) "
                "VALUES($1,$2,'active')", _OWNER, acc)
            await pool.execute(
                "INSERT INTO persona_profiles(owner_id, account_id, persona_name, is_active) "
                "VALUES($1,$2,'Ника',TRUE)", _OWNER, acc)
            # Живое на ДРУГОМ аккаунте того же владельца — его трогать нельзя.
            await pool.execute(
                "INSERT INTO keyword_watchers(owner_id, account_id, chat_ref, keywords, status) "
                "VALUES($1,$2,'@other',$3::jsonb,'active')", _OWNER, other,
                json.dumps(["доставка"]))
            seen = await td.preview(pool, _OWNER, acc)
            async with pool.acquire() as conn, conn.transaction():
                await conn.execute("DELETE FROM tg_accounts WHERE id=$1 AND owner_id=$2",
                                   acc, _OWNER)
                stopped = await td.teardown(conn, _OWNER, acc)
            paused = await pool.fetchrow(
                "SELECT status, last_error FROM keyword_watchers "
                "WHERE owner_id=$1 AND account_id=$2", _OWNER, acc)
            untouched = await pool.fetchval(
                "SELECT status FROM keyword_watchers WHERE owner_id=$1 AND account_id=$2",
                _OWNER, other)
            plan = await pool.fetchval(
                "SELECT status FROM account_warmup_plans WHERE owner_id=$1 AND account_id=$2",
                _OWNER, acc)
            persona = await pool.fetchval(
                "SELECT is_active FROM persona_profiles WHERE owner_id=$1 AND account_id=$2",
                _OWNER, acc)
            # Повтор уборки ничего не считает второй раз.
            async with pool.acquire() as conn, conn.transaction():
                twice = await td.teardown(conn, _OWNER, acc)
            for owner in (_OWNER, _ALIEN):
                await pool.execute("DELETE FROM keyword_watchers WHERE owner_id=$1", owner)
                await pool.execute("DELETE FROM account_warmup_plans WHERE owner_id=$1", owner)
                await pool.execute("DELETE FROM persona_profiles WHERE owner_id=$1", owner)
                await pool.execute("DELETE FROM tg_accounts WHERE owner_id=$1", owner)
            return seen, stopped, dict(paused), untouched, plan, persona, twice
        finally:
            await pool.close()

    seen, stopped, paused, untouched, plan, persona, twice = _run(go())
    assert seen["counts"]["keyword_watchers"] == 1
    assert "⏹ Остановится 1 перехват слов" in seen["lines"]
    assert "⏹ Остановится 1 план прогрева" in seen["lines"]
    assert "⏹ Остановится 1 ИИ-собеседник" in seen["lines"]
    assert stopped == {"keyword_watchers": 1, "persona_profiles": 1,
                       "bot_sales_personas": 0, "account_warmup_plans": 1}, stopped
    # Перехват остановлен с причиной словами, а не удалён молча.
    assert paused["status"] == "paused" and "Аккаунт удалён" in paused["last_error"]
    assert plan == "stopped" and persona is False
    # Соседний аккаунт того же владельца не тронут.
    assert untouched == "active"
    assert twice == {"keyword_watchers": 0, "persona_profiles": 0,
                     "bot_sales_personas": 0, "account_warmup_plans": 0}, twice
