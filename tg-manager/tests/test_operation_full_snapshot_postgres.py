"""A detail response must not combine before- and after-settlement results."""
import os
from urllib.parse import urlsplit

import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from services import mini_app_api, mini_app_operations
from services.mini_app_auth import make_token


@pytest.mark.asyncio
async def test_full_operation_evidence_uses_one_observation_when_stop_settles(monkeypatch):
    dsn = os.getenv("INFRAGRAM_TEST_DSN")
    if not dsn:
        pytest.skip("disposable PostgreSQL required")
    assert urlsplit(dsn).hostname in {"127.0.0.1", "localhost", "::1"}
    key, owner = "operation-cancel-snapshot-fixture", 97112341
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: key)
    auth = {"Authorization": "Bearer " + make_token(owner, key)}
    foreign = {"Authorization": "Bearer " + make_token(owner + 1, key)}
    async with asyncpg.create_pool(dsn, min_size=1, max_size=2) as db:
        op = await db.fetchval("""
            INSERT INTO operation_queue(owner_id,op_type,status,total_items,done_items,params,result,finished_at)
            VALUES($1,'check_accounts_health','cancelled',4,1,'{}',NULL,now()) RETURNING id
        """, owner)
        try:
            await db.execute("""
                INSERT INTO operation_log(op_id,step_num,target,status,message)
                VALUES($1,1,'before','ok','synthetic before')
            """, op)

            class AfterQueueRead:
                updated = False

                def __getattr__(self, name):
                    return getattr(db, name)

                async def fetchrow(self, sql, *args, **kwargs):
                    row = await db.fetchrow(sql, *args, **kwargs)
                    if not self.updated and args == (op, owner) and "_params" in sql and "_result" in sql:
                        self.updated = True
                        async with db.acquire() as writer, writer.transaction():
                            await writer.execute("""
                                UPDATE operation_queue SET done_items=2,
                                    result='{"status":"cancelled","summary":"worker settled"}'::jsonb
                                WHERE id=$1 AND owner_id=$2
                            """, op, owner)
                            await writer.execute("""
                                INSERT INTO operation_log(op_id,step_num,target,status,message)
                                VALUES($1,2,'after','ok','synthetic after')
                            """, op)
                    return row

            meter = AfterQueueRead()
            app = web.Application()
            mini_app_operations.setup_routes(app, meter)
            async with TestClient(TestServer(app)) as client:
                path = f"/api/miniapp/operation/{op}"
                assert (await client.get(path, headers=foreign)).status == 404
                assert not meter.updated
                r = await client.get(path, headers=auth)
                assert r.status == 200
                body = await r.json()
                assert meter.updated, "fixture must commit the receipt after the main detail read"
                assert not ({"counts", "event_target", "event_status", "message", "age_s", "event_id"} & body.keys())
                assert (body["lifecycle"], body["done_items"], body["targets"]["seen"],
                        body["last_event"]["target"]) == ("stopping",1,1,"before")
                later = await client.get(path, headers=auth)
                body = await later.json()
                assert later.status == 200
                assert (body["lifecycle"], body["done_items"], body["targets"]["seen"],
                        body["last_event"]["target"]) == ("stopped",2,2,"after")
        finally:
            await db.execute("DELETE FROM operation_queue WHERE id=$1 AND owner_id=$2", op, owner)
