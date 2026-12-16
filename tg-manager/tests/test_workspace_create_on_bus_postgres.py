"""Создание пространства идёт командой шины и держит прежний контракт.

`database.db.create_workspace` стал тонким входом в `core/domain/workspaces`.
Экран и бот на него опираются так:
* повтор по тому же ключу — тот же id и одна строка;
* ключ — UUID любой версии (экран не требует v4);
* пространство удалили — поздний повтор получает `WorkspaceCreateConflict`;
* сбой базы поднимается ИСХОДНЫМ исключением: экран по его типу отличает
  «таблицы ещё нет» от прочего, а шина такие исключения сворачивает в
  квитанцию `failed`.
"""
from __future__ import annotations

import asyncio
import os
import uuid

import pytest

from database import db

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
OWNER = 994601


class _Boom(Exception):
    pass


class _Conn:
    async def fetchrow(self, *a):
        raise _Boom("таблицы нет")

    def transaction(self):
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class _Pool:
    def acquire(self):
        return _Conn()


def test_database_error_reaches_the_caller_as_is():
    with pytest.raises(_Boom):
        asyncio.run(db.create_workspace(_Pool(), OWNER, "ws"))


@pytest.mark.skipif(not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")
async def test_retry_replay_and_conflict_through_the_bus():
    import asyncpg

    pool = await asyncpg.create_pool(DSN, min_size=1, max_size=8)
    try:
        await pool.execute("INSERT INTO platform_users(user_id) VALUES($1) ON CONFLICT DO NOTHING", OWNER)
        await pool.execute("DELETE FROM workspaces WHERE owner_id=$1", OWNER)
        await pool.execute("DELETE FROM workspace_create_receipts WHERE owner_id=$1", OWNER)

        key = uuid.uuid1()  # не v4: старые клиенты так могут
        ids = await asyncio.gather(*[
            db.create_workspace(pool, OWNER, "пространство", "описание", request_id=key)
            for _ in range(8)])
        assert len(set(ids)) == 1
        assert await pool.fetchval("SELECT count(*) FROM workspaces WHERE owner_id=$1", OWNER) == 1
        assert await pool.fetchval(
            "SELECT role FROM workspace_members WHERE workspace_id=$1 AND user_id=$2", ids[0], OWNER) == "owner"

        with pytest.raises(db.WorkspaceCreateConflict):
            await db.create_workspace(pool, OWNER, "другое", "описание", request_id=key)

        await pool.execute("DELETE FROM workspaces WHERE id=$1", ids[0])
        with pytest.raises(db.WorkspaceCreateConflict):
            await db.create_workspace(pool, OWNER, "пространство", "описание", request_id=key)

        assert await db.create_workspace(pool, OWNER, "без ключа") > 0
    finally:
        await pool.execute("DELETE FROM workspaces WHERE owner_id=$1", OWNER)
        await pool.execute("DELETE FROM workspace_create_receipts WHERE owner_id=$1", OWNER)
        await pool.close()
