"""Signed operation-list requests see a coherent owner-scoped PostgreSQL observation."""
import os
from contextlib import asynccontextmanager
from urllib.parse import urlsplit

import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from services import mini_app_api, mini_app_operations
from services.mini_app_auth import make_token


@pytest.mark.asyncio
@pytest.mark.parametrize("changes", ["promotion", "demotion", "failed_target", "count_fallback"])
async def test_operation_page_and_total_share_the_same_observation(monkeypatch, changes):
    dsn = os.getenv("INFRAGRAM_TEST_DSN")
    if not dsn:
        pytest.skip("disposable PostgreSQL required")
    assert urlsplit(dsn).hostname in {"127.0.0.1", "localhost", "::1"}
    key, owner = "operation-list-snapshot-fixture", 97112355
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: key)

    def headers(uid):
        return {"Authorization": "Bearer " + make_token(uid, key)}

    async with asyncpg.create_pool(dsn, min_size=1, max_size=2) as db:
        async def seed(uid, status, age):
            return await db.fetchval("""
                INSERT INTO operation_queue(owner_id,op_type,status,label,created_at)
                VALUES($1,'check_accounts_health',$2,'Paginated fixture',now()-make_interval(secs=>$3))
                RETURNING id
            """, uid, status, age)

        old = await seed(owner, "running", 10)
        new = await seed(owner, "running" if changes == "demotion" else "pending", 0)
        other = await seed(owner + 1, "running", 0)
        if changes == "failed_target":
            await db.execute("""
                INSERT INTO operation_log(op_id,step_num,target,status,message)
                VALUES($1,1,'old-target','error','synthetic'),
                       ($2,1,'link_fallback','error','service marker')
            """, old, new)

        class Observed:
            committed = False

            def __init__(self, connection):
                self.connection = connection

            def __getattr__(self, name):
                return getattr(self.connection, name)

            @asynccontextmanager
            async def acquire(self):
                async with db.acquire() as reader:
                    yield Observed(reader)

            async def fetch(self, sql, *args):
                if changes == "count_fallback" and "GROUP BY status" in sql:
                    await self.connection.execute("SELECT 1/0")
                rows = await self.connection.fetch(sql, *args)
                boundary = ("ORDER BY oq.created_at" if changes in {"failed_target", "count_fallback"}
                            else "GROUP BY status")
                if not root.committed and args[0] == owner and (boundary in sql or "operation_page_snapshot" in sql):
                    async with db.acquire() as writer, writer.transaction():
                        if changes == "failed_target":
                            await writer.execute("""
                                INSERT INTO operation_log(op_id,step_num,target,status,message)
                                VALUES($1,1,'new-target','error','synthetic')
                            """, new)
                        else:
                            await writer.execute("""
                                UPDATE operation_queue SET status=$1 WHERE id=$2 AND owner_id=$3
                            """, "paused" if changes == "demotion" else "running", new, owner)
                    root.committed = True
                return rows

        root = Observed(db)
        try:
            app = web.Application()
            mini_app_operations.setup_routes(app, root)
            async with TestClient(TestServer(app)) as client:
                path = "/api/miniapp/operations?q=Paginated+fixture&days=7&op_type=check_accounts_health&limit=1"
                path += "&has_errors=1" if changes == "failed_target" else "&status=running"
                assert (await client.get(path)).status == 401
                unrelated = await client.get(path, headers=headers(owner + 1))
                assert unrelated.status == 200
                foreign = await unrelated.json()
                assert foreign["counts"] == ({} if changes == "count_fallback" else {"running": 1})
                assert [r["id"] for r in foreign["operations"]] == ([] if changes == "failed_target" else [other])
                assert not root.committed

                async def fetch(url):
                    response = await client.get(url, headers=headers(owner))
                    assert response.status == 200
                    return await response.json()

                first = await fetch(path)
                assert root.committed, "writer must commit before the route completes"
                if changes == "demotion":
                    assert first["counts"] == {"running": 2}
                    assert (first["total"], first["page"]["has_more"]) == (2, True)
                    assert [r["id"] for r in first["operations"]] == [new]
                else:
                    assert first["counts"] == ({} if changes == "count_fallback" else
                                                {"running": 1, "pending": 1})
                    assert (first["total"], first["page"]["has_more"]) == (1, False)
                    assert [r["id"] for r in first["operations"]] == [old]
                    if changes == "failed_target":
                        assert first["operations"][0]["err_cnt"] == 1
                later = await fetch(path)
                if changes == "demotion":
                    assert later["counts"] == {"running": 1, "paused": 1}
                    assert (later["total"], later["page"]["has_more"]) == (1, False)
                    assert [r["id"] for r in later["operations"]] == [old]
                else:
                    assert later["counts"] == {
                        "promotion": {"running": 2},
                        "failed_target": {"running": 1, "pending": 1},
                        "count_fallback": {},
                    }[changes]
                    assert (later["total"], later["page"]["has_more"]) == (2, True)
                    assert [r["id"] for r in later["operations"]] == [new]
                    if changes == "failed_target":
                        assert later["operations"][0]["err_cnt"] == 1
                    last = await fetch(path + "&offset=1")
                    assert (last["total"], last["page"]["has_more"]) == (2, False)
                    assert [r["id"] for r in last["operations"]] == [old]
                empty = await fetch(path + "&offset=999")
                assert empty["operations"] == [] and not empty["page"]["has_more"]
                assert empty["total"] == later["total"]
        finally:
            await db.execute("DELETE FROM operation_queue WHERE id=ANY($1::bigint[])", [old, new, other])
