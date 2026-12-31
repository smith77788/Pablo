"""Предпросмотр повтора недоставленным на НАСТОЯЩЕМ Postgres.

ДАННЫЕ СИНТЕТИЧЕСКИЕ, в Telegram ничего не уходит. Замыслы 2, 7 и 8.
"""
from __future__ import annotations

import asyncio
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(not DSN, reason="нужен живой Postgres")

_ME = 990_998_201
_ALIEN = 990_998_202
_BOT = 990_998_777


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


async def _clean(pool):
    await pool.execute(
        "DELETE FROM broadcast_delivery_log WHERE broadcast_id IN "
        "(SELECT id FROM broadcasts WHERE created_by = ANY($1::bigint[]))",
        [_ME, _ALIEN])
    await pool.execute(
        "DELETE FROM broadcasts WHERE created_by = ANY($1::bigint[])", [_ME, _ALIEN])
    await pool.execute("DELETE FROM bot_users WHERE bot_id=$1", _BOT)
    await pool.execute("DELETE FROM managed_bots WHERE bot_id=$1", _BOT)


async def _seed(pool, *, pruned=False):
    await _clean(pool)
    await pool.execute(
        "INSERT INTO managed_bots(token, bot_id, added_by, is_active) "
        "VALUES($1,$2,$3,TRUE)", "999:synthetic-not-a-real-token", _BOT, _ME)
    # Четверо живых подписчиков, один заблокировал бота, один подозрительный.
    for n, (blocked, suspect) in enumerate(
            [(False, False)] * 4 + [(True, False), (False, True)], start=1):
        await pool.execute(
            "INSERT INTO bot_users(bot_id, user_id, is_active, is_blocked, suspect) "
            "VALUES($1,$2,TRUE,$3,$4)", _BOT, 7_000_000 + n, blocked, suspect)
    bc = await pool.fetchval(
        "INSERT INTO broadcasts(bot_id, message_text, total_users, status, "
        "created_by, delivery_log_pruned) VALUES($1,'текст',4,'done',$2,$3) "
        "RETURNING id", _BOT, _ME, pruned)
    # Один из четверых живых уже получил.
    await pool.execute(
        "INSERT INTO broadcast_delivery_log(broadcast_id, user_id) VALUES($1,$2)",
        bc, 7_000_001)
    return bc


def test_schitaet_tolko_zhivykh_i_ne_stavit_operatsiyu():
    import asyncpg
    from services import broadcaster

    async def go():
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        try:
            bc = await _seed(pool)
            prev = await broadcaster.undelivered_preview(pool, _ME, bc)
            ops = await pool.fetchval(
                "SELECT count(*) FROM operation_queue WHERE owner_id=$1", _ME)
            made = await pool.fetchval(
                "SELECT count(*) FROM broadcasts WHERE created_by=$1", _ME)
            alien = await broadcaster.undelivered_preview(pool, _ALIEN, bc)
            await _clean(pool)
            return prev, ops, made, alien
        finally:
            await pool.close()

    prev, ops, made, alien = _run(go())
    # Четыре живых минус один получивший: заблокировавший и подозрительный
    # в повтор не идут.
    assert prev["ok"] is True and prev["total_users"] == 3, prev
    assert prev["words"] == "повтор уйдёт 3 получателям, которым рассылка не дошла"
    assert ops == 0 and made == 1, "предпросмотр ничего не ставит и не создаёт"
    assert alien == {"ok": False, "error": "Рассылка не найдена", "code": 404}


def test_vychishchennyi_zhurnal_otkazyvaet_do_nazhatiya():
    import asyncpg
    from services import broadcaster

    async def go():
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        try:
            bc = await _seed(pool, pruned=True)
            prev = await broadcaster.undelivered_preview(pool, _ME, bc)
            await _clean(pool)
            return prev
        finally:
            await pool.close()

    prev = _run(go())
    assert prev["ok"] is False and prev["code"] == 409
    assert "удалён по сроку хранения" in prev["error"]
