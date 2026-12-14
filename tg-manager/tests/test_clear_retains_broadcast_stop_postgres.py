"""Clearing history must not erase the durable source for an unfinished stop."""
import asyncio
import json
import os
from pathlib import Path
from urllib.parse import urlsplit

import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")


@pytest.mark.asyncio
@pytest.mark.skipif(not DSN, reason="requires disposable PostgreSQL")
@pytest.mark.parametrize("rollback_first", [False, True])
async def test_clear_retains_source_until_linked_stop_commits(monkeypatch, rollback_first):
    from database import db
    from services import mini_app_api, mini_app_operations
    from services.mini_app_auth import make_token

    assert urlsplit(DSN).hostname in {"127.0.0.1", "localhost", "::1"}
    owner, other, bot = 87999701, 87999702, 87999703
    secret = "1234:local-clear-receipt-fixture"
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: secret)
    headers = {"Authorization": "Bearer " + make_token(owner, secret)}
    pool = await asyncpg.create_pool(DSN, min_size=1, max_size=4)
    bc = None
    try:
        await pool.execute(
            "INSERT INTO managed_bots(token,bot_id,username,is_active,added_by) "
            "VALUES('not-a-real-token',$1,'local_clear_fixture',FALSE,$2)", bot, owner,
        )
        bc = await pool.fetchval(
            "INSERT INTO broadcasts(bot_id,message_text,total_users,created_by,status) "
            "VALUES($1,'synthetic receipt only',0,$2,'running') RETURNING id", bot, owner,
        )
        source = await pool.fetchval(
            "INSERT INTO operation_queue(owner_id,op_type,status,params,finished_at) "
            "VALUES($1,'run_broadcast','cancelled',$2,now()-interval '8 days') RETURNING id",
            owner, json.dumps({"broadcast_id": bc}),
        )
        ordinary, foreign = [
            await pool.fetchval(
                "INSERT INTO operation_queue(owner_id,op_type,status,params,finished_at) "
                "VALUES($1,'check_accounts_health','done','{}',now()-interval '8 days') RETURNING id",
                uid,
            )
            for uid in (owner, other)
        ]
        app = web.Application()
        mini_app_operations.setup_routes(app, pool)
        async with TestClient(TestServer(app)) as client:
            async with pool.acquire() as stop_conn:
                tx = stop_conn.transaction()
                await tx.start()
                try:
                    # The stop updates the durable child but has not committed.
                    assert await db.cancel_operation_broadcast_rows(stop_conn, source, owner) == [bc]
                    async with asyncio.timeout(2):
                        async with client.post("/api/miniapp/operations/clear", headers=headers) as response:
                            assert response.status == 200
                            assert (await response.json())["deleted"] == 1
                    assert await pool.fetchval("SELECT status FROM operation_queue WHERE id=$1", source) == "cancelled"
                    assert not await pool.fetchval("SELECT 1 FROM operation_queue WHERE id=$1", ordinary)
                finally:
                    if rollback_first:
                        await tx.rollback()
                    else:
                        await tx.commit()
            if rollback_first:
                assert await pool.fetchval("SELECT status FROM broadcasts WHERE id=$1", bc) == "running"
                async with client.post("/api/miniapp/operations/clear", headers=headers) as response:
                    assert (await response.json())["deleted"] == 0
                assert await pool.fetchval("SELECT status FROM operation_queue WHERE id=$1", source) == "cancelled"
                assert await db.cancel_operation_broadcast_rows(pool, source, owner) == [bc]
            assert await pool.fetchval("SELECT status FROM broadcasts WHERE id=$1", bc) == "cancelled"
            async with client.post("/api/miniapp/operations/clear", headers=headers) as response:
                assert response.status == 200
                assert (await response.json())["deleted"] == 1
            assert not await pool.fetchval("SELECT 1 FROM operation_queue WHERE id=$1", source)
            assert await pool.fetchval("SELECT status FROM operation_queue WHERE id=$1", foreign) == "done"
    finally:
        await pool.execute("DELETE FROM operation_queue WHERE owner_id=ANY($1::bigint[])", [owner, other])
        if bc is not None:
            await pool.execute("DELETE FROM broadcasts WHERE id=$1 AND created_by=$2", bc, owner)
        await pool.execute("DELETE FROM managed_bots WHERE bot_id=$1 AND added_by=$2", bot, owner)
        await pool.close()

def test_all_existing_history_clear_surfaces_keep_cancel_authority():
    root = Path(__file__).resolve().parents[1]
    scopes = {
        "bot/handlers/admin.py": "WITH d AS (DELETE FROM operation_queue oq",
        "bot/handlers/mass_ops.py": "DELETE FROM operation_queue oq",
        "services/mini_app_operations.py": "DELETE FROM operation_queue oq",
    }
    for relative, marker in scopes.items():
        source = (root / relative).read_text(encoding="utf-8")
        assert source.count(marker) == 1
        i = source.index(marker)
        assert "BROADCAST_STOP_SOURCE_RETENTION_SQL" in source[i:i+800], relative
