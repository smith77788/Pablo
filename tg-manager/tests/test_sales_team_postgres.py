"""Команда продаж на НАСТОЯЩЕМ Postgres: приглашение, роли, права, релей.

Нужен INFRAGRAM_TEST_DSN, как у остальных postgres-тестов.
"""
from __future__ import annotations

import asyncio
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")

_OWNER, _STRANGER = 990_445_001, 990_445_002
_ADMIN, _MGR, _OP = 990_445_011, 990_445_012, 990_445_013
_BOT, _STRANGER_BOT = 990_445_101, 990_445_102
_ALL = [_OWNER, _STRANGER, _ADMIN, _MGR, _OP]


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


async def _clean(pool):
    await pool.execute("DELETE FROM sales_team WHERE owner_id = ANY($1::bigint[])", _ALL)
    await pool.execute("DELETE FROM sales_team_invites WHERE owner_id = ANY($1::bigint[])", _ALL)
    await pool.execute("DELETE FROM bot_sales_dialogs WHERE owner_id = ANY($1::bigint[])", _ALL)
    await pool.execute("DELETE FROM managed_bots WHERE bot_id = ANY($1::bigint[])",
                       [_BOT, _STRANGER_BOT])


async def _pool():
    import asyncpg
    pool = await asyncpg.create_pool(DSN, min_size=1, max_size=3)
    await _clean(pool)
    await pool.execute(
        "INSERT INTO managed_bots(token, bot_id, username, added_by) VALUES"
        "('t-st-1', $1, 'shop_bot', $2), ('t-st-2', $3, 'other_bot', $4)",
        _BOT, _OWNER, _STRANGER_BOT, _STRANGER)
    return pool


def test_приглашение_роли_и_права():
    from services import sales_team as st

    async def body():
        pool = await _pool()
        try:
            code = await st.create_invite(pool, _OWNER, _OWNER, "admin")
            assert (await st.accept_invite(pool, code, _ADMIN, "Ада"))["role"] == "admin"
            with pytest.raises(st.TeamError):
                await st.accept_invite(pool, code, _MGR, "чужой")  # ссылка одноразовая
            with pytest.raises(st.TeamError):
                await st.create_invite(pool, _OWNER, _ADMIN, "admin")
            c2 = await st.create_invite(pool, _OWNER, _ADMIN, "manager")
            c3 = await st.create_invite(pool, _OWNER, _ADMIN, "operator")
            await st.accept_invite(pool, c2, _MGR, "Мира")
            await st.accept_invite(pool, c3, _OP, "Олег")
            with pytest.raises(st.TeamError):
                await st.create_invite(pool, _OWNER, _STRANGER, "operator")
            own = await st.create_invite(pool, _OWNER, _OWNER, "manager")
            with pytest.raises(st.TeamError):
                await st.accept_invite(pool, own, _OWNER, "я")

            assert await st.recipients(pool, _OWNER, "order") == [_ADMIN, _MGR]
            await st.set_shift(pool, _ADMIN, False)
            await st.set_shift(pool, _MGR, False)
            assert await st.recipients(pool, _OWNER, "order") == [_OWNER]
            assert await st.recipients(pool, _OWNER, "handoff") == [_OP]

            assert await st.bot_owner_for(pool, _OP, _BOT) == _OWNER
            assert await st.bot_owner_for(pool, _OP, _STRANGER_BOT) is None

            with pytest.raises(st.TeamError):
                await st.remove_member(pool, _OWNER, _MGR, _OP)
            assert await st.remove_member(pool, _OWNER, _ADMIN, _OP)
            with pytest.raises(st.TeamError):
                await st.remove_member(pool, _OWNER, _ADMIN, _ADMIN)
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_человек_команды_берёт_диалог_и_отвечает_через_релей():
    from database import db
    from database.repos import relay
    from services import sales_desk as sd
    from services import sales_team as st

    async def body():
        pool = await _pool()
        try:
            code = await st.create_invite(pool, _OWNER, _OWNER, "operator")
            await st.accept_invite(pool, code, _OP, "Олег")
            await pool.execute(
                "INSERT INTO bot_sales_dialogs(bot_id, customer_chat_id, owner_id) "
                "VALUES($1, 701, $2)", _BOT, _OWNER)
            assert not await sd.take_dialog(pool, _STRANGER, _BOT, 701)
            assert await sd.take_dialog(pool, _OP, _BOT, 701)
            assert await pool.fetchval(
                "SELECT assigned_user_id FROM bot_sales_dialogs WHERE bot_id=$1 "
                "AND customer_chat_id=701", _BOT) == _OP
            assert await st.recipients(pool, _OWNER, "message", assigned_user_id=_OP) == [_OP]

            sid = await db.get_or_create_relay_session(pool, _BOT, 701, "c", "C")
            # Одно и то же сообщение №9 у оператора и у владельца — разные чаты.
            await relay.save_forwarded(pool, sid, "клиент", 9, _OP)
            assert (await db.find_session_by_forwarded_msg(pool, 9, _OP))["user_id"] == 701
            assert await db.find_session_by_forwarded_msg(pool, 9, _OWNER) is None, \
                "сообщение №9 в чате владельца — другое сообщение"
            assert await db.find_session_by_forwarded_msg(pool, 9, _STRANGER) is None

            assert await sd.return_to_bot(pool, _OP, _BOT, 701)
            assert await pool.fetchval(
                "SELECT assigned_user_id FROM bot_sales_dialogs WHERE bot_id=$1 "
                "AND customer_chat_id=701", _BOT) is None
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())
