"""Routine cleanup preserves pending operation receipts; no external execution."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from tests.isolated_migrated_pg import migrated_local_dsn  # noqa: F401

OWNER = 9724492


async def _seed(pool, owner=OWNER):
    return await pool.fetchval(
        """INSERT INTO operation_queue(owner_id, op_type, status, params, created_at, finished_at)
           VALUES ($1, 'check_accounts_health', 'failed', '{}',
                   now() - interval '400 days', now() - interval '399 days') RETURNING id""",
        owner,
    )


async def _mark(pool, oid):
    await pool.execute(
        "UPDATE operation_queue SET dead_letter_receipt_due_at=now() WHERE id=$1",
        oid,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("surface", ["miniapp", "bot", "maintenance", "admin"])
async def test_cleanup_skips_owned_pending_receipt_but_removes_ordinary_history(
    monkeypatch, migrated_local_dsn, surface,
):
    from bot.handlers import admin, mass_ops
    from services import db_maintenance, mini_app_api, mini_app_operations
    from services.mini_app_auth import make_token

    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=3) as pool:
        pending, ordinary = await _seed(pool), await _seed(pool)
        await _mark(pool, pending)
        for oid in (pending, ordinary):
            await pool.execute(
                "INSERT INTO operation_log(op_id,step_num,target,status) VALUES($1,1,'synthetic','ok')",
                oid,
            )
        await pool.execute(
            "UPDATE operation_queue SET dead_letter_receipt_due_at=now(), result='{\"ok\":1}' WHERE id=$1",
            ordinary,
        )
        foreign = await _seed(pool, OWNER + 1) if surface in ("miniapp", "bot") else None
        if surface == "miniapp":
            secret = "synthetic-pending-cleanup"
            monkeypatch.setattr(mini_app_api, "_bot_token", lambda: secret)
            app = web.Application()
            mini_app_operations.setup_routes(app, pool)
            async with TestClient(TestServer(app)) as client:
                async with client.post("/api/miniapp/operations/clear", headers={
                    "Authorization": "Bearer " + make_token(OWNER, secret),
                }) as resp:
                    assert resp.status == 200, await resp.text()
                    assert (await resp.json())["deleted"] == 1
        elif surface == "bot":
            callback = SimpleNamespace(from_user=SimpleNamespace(id=OWNER), answer=AsyncMock())
            monkeypatch.setattr(mass_ops, "cb_queue", AsyncMock())
            await mass_ops.cb_clear_completed(callback, pool)
            assert callback.answer.await_args.args[0] == "Удалено 1 записей."
        elif surface == "admin":
            monkeypatch.setattr(admin, "_is_admin", lambda uid: uid == OWNER)
            await pool.execute(
                "INSERT INTO admin_state(admin_id,state,data) VALUES($1,'cleanup','')", OWNER,
            )
            message = SimpleNamespace(
                from_user=SimpleNamespace(id=OWNER), text="CLEAN", answer=AsyncMock(),
            )
            await admin.handle_admin_message(message, pool, None)
            assert "Операций удалено: <b>1</b>" in message.answer.await_args.args[0]
        else:
            assert await db_maintenance._prune_operation_log(pool) == (1, None)
        assert await pool.fetchval(
            "SELECT count(*) FROM operation_log WHERE op_id=$1 AND status='ok'", pending,
        ) == 1
        assert await pool.fetchval("SELECT journal_pruned FROM operation_queue WHERE id=$1", pending) is False
        assert await pool.fetchval("SELECT count(*) FROM operation_log WHERE op_id=$1", ordinary) == 0
        if foreign is not None:
            assert await pool.fetchval("SELECT owner_id FROM operation_queue WHERE id=$1", foreign) == OWNER + 1


@pytest.mark.asyncio
async def test_pruner_rechecks_pending_receipt_after_candidate_read(migrated_local_dsn):
    from services import db_maintenance

    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=3) as pool:
        op = await _seed(pool)
        await pool.execute(
            "INSERT INTO operation_log(op_id,step_num,target,status) VALUES($1,1,'synthetic','ok')", op,
        )

        class Interleave:
            def __getattr__(self, name):
                return getattr(pool, name)

            async def fetch(self, sql, *args):
                rows = await pool.fetch(sql, *args)
                if any(row["id"] == op for row in rows):
                    await _mark(pool, op)
                return rows

        assert await db_maintenance._prune_operation_log(Interleave()) == (0, None)
        assert await pool.fetchval("SELECT journal_pruned FROM operation_queue WHERE id=$1", op) is False
        assert await pool.fetchval("SELECT count(*) FROM operation_log WHERE op_id=$1", op) == 1


@pytest.mark.asyncio
async def test_housekeeping_preserves_pending_queue_when_journal_is_empty(monkeypatch, migrated_local_dsn):
    from services import db_maintenance

    monkeypatch.setattr(db_maintenance, "_RETENTION", [])
    monkeypatch.setattr(db_maintenance, "audience_retention_days", lambda: 0)
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=3) as pool:
        pending, ordinary = await _seed(pool), await _seed(pool)
        await _mark(pool, pending)
        result = await db_maintenance.run_once(pool)
        assert result["operation_queue(done)"] == 1
        assert await pool.fetchval("SELECT id FROM operation_queue WHERE id=$1", pending) == pending
        assert await pool.fetchval("SELECT id FROM operation_queue WHERE id=$1", ordinary) is None
