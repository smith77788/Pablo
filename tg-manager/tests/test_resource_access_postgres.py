"""Проверка владения ядра (`core.security.access`) на живой базе.

Для КАЖДОЙ строки таблицы владения `OWNERSHIP`: свой ресурс проходит, чужой
и несуществующий отбиваются одинаково (`AccessDenied`), мусор вместо id —
тоже отказ, а не 500 из базы. Тест сам перебирает `OWNERSHIP`, поэтому новая
строка таблицы без фикстуры здесь краснеет сразу (`_ROWS` обязан её знать).

И шина: команда аккаунта с чужим id не меняет строку и отвечает «не найден»,
как на несуществующий.
"""
from __future__ import annotations

import os
import uuid

import pytest

from core.security import access
from core.security.access import AccessDenied, assert_resource_access, assert_workspace_role, owned_ids

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")

OWNER, OTHER = 994501, 994502
CONTACT_OWN, CONTACT_OTHER = uuid.uuid4(), uuid.uuid4()

# тип ресурса → (INSERT для владельца $1, вернуть id). Значения синтетические.
_ROWS = {
    "account": "INSERT INTO tg_accounts(owner_id, session_str, phone) VALUES($1,'x','+0') RETURNING id",
    "channel": "INSERT INTO managed_channels(owner_id, channel_id, acc_id) VALUES($1,-100,0) RETURNING id",
    "proxy": "INSERT INTO user_proxies(owner_id, proxy_url) VALUES($1,'socks5://x') RETURNING id",
    "operation": "INSERT INTO operation_queue(owner_id, op_type, status) VALUES($1,'probe','done') RETURNING id",
    "bot": ("INSERT INTO managed_bots(bot_id, added_by, token) SELECT b, $1, 'probe-' || b FROM "
            "(SELECT COALESCE(MAX(bot_id), $1 * 100) + 1 AS b FROM managed_bots WHERE added_by=$1) n "
            "RETURNING bot_id"),
    "deal": "INSERT INTO crm_deals(owner_id, title) VALUES($1,'сделка') RETURNING id",
    "contact": "INSERT INTO unified_contacts(id, owner_id) VALUES($2,$1) RETURNING id",
    "vault_message": "INSERT INTO vault_messages(owner_id, chat_id, msg_id) VALUES($1,1,1) RETURNING id",
    "workspace": "INSERT INTO workspaces(owner_id, name) VALUES($1,'ws') RETURNING id",
}


async def _pool():
    import asyncpg

    pool = await asyncpg.create_pool(DSN, min_size=1, max_size=4)
    await _cleanup(pool)
    for uid in (OWNER, OTHER):
        await pool.execute(
            "INSERT INTO platform_users(user_id) VALUES($1) ON CONFLICT DO NOTHING", uid)
    return pool


async def _cleanup(pool):
    for rtype, spec in access.OWNERSHIP.items():
        await pool.execute(
            f"DELETE FROM {spec.table} WHERE {spec.owner_column} = ANY($1::bigint[])", [OWNER, OTHER])


async def _make(pool, rtype, owner):
    sql = _ROWS[rtype]
    contact = CONTACT_OWN if owner == OWNER else CONTACT_OTHER
    args = (owner, contact) if "$2" in sql else (owner,)
    return await pool.fetchval(sql, *args)


def test_every_ownership_row_has_a_fixture():
    assert set(_ROWS) == set(access.OWNERSHIP)


async def test_own_passes_foreign_and_missing_are_refused_alike():
    pool = await _pool()
    try:
        for rtype in access.OWNERSHIP:
            mine = await _make(pool, rtype, OWNER)
            theirs = await _make(pool, rtype, OTHER)
            await assert_resource_access(pool, OWNER, rtype, mine)
            await assert_resource_access(pool, OWNER, rtype, str(mine))
            async with pool.acquire() as conn, conn.transaction():
                await assert_resource_access(conn, OWNER, rtype, mine, for_update=True)
            missing = uuid.uuid4() if isinstance(mine, uuid.UUID) else 2**31 - 1
            for bad in (theirs, missing, "1 OR 1=1", None, True, -1, 0, 2**31, 2**63):
                with pytest.raises(AccessDenied):
                    await assert_resource_access(pool, OWNER, rtype, bad)
            assert await owned_ids(pool, OWNER, rtype, [mine, theirs, "мусор", missing]) == {mine}
            assert await owned_ids(pool, OWNER, rtype, []) == set()
    finally:
        await _cleanup(pool)
        await pool.close()


async def test_soft_deleted_bot_and_inactive_workspace_are_not_accessible():
    pool = await _pool()
    try:
        bot = await _make(pool, "bot", OWNER)
        await pool.execute("UPDATE managed_bots SET deleted_at=now() WHERE bot_id=$1", bot)
        with pytest.raises(AccessDenied):
            await assert_resource_access(pool, OWNER, "bot", bot)
        ws = await _make(pool, "workspace", OWNER)
        await pool.execute("UPDATE workspaces SET is_active=false WHERE id=$1", ws)
        with pytest.raises(AccessDenied):
            await assert_resource_access(pool, OWNER, "workspace", ws)
    finally:
        await _cleanup(pool)
        await pool.close()


async def test_workspace_role_needs_membership_in_an_active_workspace():
    pool = await _pool()
    try:
        ws = await _make(pool, "workspace", OWNER)
        await pool.execute(
            "INSERT INTO workspace_members(workspace_id, user_id, role) VALUES($1,$2,'owner'),($1,$3,'viewer')",
            ws, OWNER, OTHER)
        assert await assert_workspace_role(pool, OWNER, ws, ("owner", "admin")) == "owner"
        assert await assert_workspace_role(pool, OTHER, ws) == "viewer"
        with pytest.raises(AccessDenied):
            await assert_workspace_role(pool, OTHER, ws, ("owner", "admin"))
        with pytest.raises(AccessDenied):
            await assert_workspace_role(pool, 994503, ws)
        with pytest.raises(AccessDenied):
            await assert_workspace_role(pool, OWNER, "x")
        await pool.execute("UPDATE workspaces SET is_active=false WHERE id=$1", ws)
        with pytest.raises(AccessDenied):
            await assert_workspace_role(pool, OWNER, ws)
    finally:
        await pool.execute("DELETE FROM workspace_members WHERE user_id = ANY($1::bigint[])", [OWNER, OTHER])
        await _cleanup(pool)
        await pool.close()


async def test_account_command_on_a_foreign_id_changes_nothing():
    from core.commands import CommandContext, ReceiptStatus, bus_for
    from core.domain.accounts import commands as acc

    pool = await _pool()
    try:
        theirs = await _make(pool, "account", OTHER)
        ctx = CommandContext(owner_id=OWNER, actor_id=OWNER, db=pool)
        for name, payload in ((acc.SET_NOTE, {"note": "чужое"}), (acc.SET_META, {"label": "чужое"})):
            receipt = await bus_for(pool).dispatch(name, {**payload, "acc_id": theirs}, ctx)
            assert receipt.status is ReceiptStatus.REJECTED
            assert receipt.reason == "not_found" and receipt.message == acc.NOT_FOUND
        row = await pool.fetchrow("SELECT account_notes, first_name FROM tg_accounts WHERE id=$1", theirs)
        assert row["account_notes"] is None and row["first_name"] != "чужое"
    finally:
        await _cleanup(pool)
        await pool.close()
