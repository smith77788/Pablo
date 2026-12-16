"""A synthetic terminal write must win truthfully against a late stop."""
import json
from datetime import UTC, datetime

import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from tests.isolated_migrated_pg import migrated_local_dsn  # noqa: F401


OWNER = 9729631
KEY = "isolated-stop-last-account-ack"
FINISHED = datetime(2026, 1, 20, 12, 0, tzinfo=UTC)


async def _row(pool, status="running", ids=(11,)):
    return await pool.fetchval("""
        INSERT INTO operation_queue(owner_id,op_type,status,total_items,done_items,params)
        VALUES($1,'check_accounts_health',$2,3,1,$3::jsonb) RETURNING id
    """, OWNER, status, json.dumps({"account_ids": ids}))


def _client(pool, monkeypatch):
    from services import mini_app_api, mini_app_operations
    from services.mini_app_auth import make_token

    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: KEY)
    app = web.Application()
    mini_app_operations.setup_routes(app, pool)
    def auth(owner):
        return {"Authorization": "Bearer " + make_token(owner, KEY)}
    return TestClient(TestServer(app)), auth


@pytest.mark.asyncio
async def test_stop_last_account_does_not_acknowledge_a_lost_race(migrated_local_dsn, monkeypatch):
    from services import operation_bus

    actual_cancel = operation_bus.cancel
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=3) as pool:
        client, auth = _client(pool, monkeypatch)
        async with client:
            for status in ("done", "failed", "partial", "cancelled"):
                op_id = await _row(pool)
                completed = {"status": status, "ok": 1, "failed": 1, "total": 3, "summary": "Тестовый итог"}
                async def concurrent_finish(current_pool, oid, owner, _status=status, _result=completed):
                    assert current_pool is pool and oid == op_id and owner == OWNER
                    async with pool.acquire() as writer:
                        assert json.loads(await writer.fetchval("SELECT params FROM operation_queue WHERE id=$1", oid))["stopped_account_ids"] == [11]
                        await writer.execute("""
                            UPDATE operation_queue SET status=$2, finished_at=$3, result=$4::jsonb
                             WHERE id=$1 AND owner_id=$5
                        """, oid, _status, FINISHED, json.dumps(_result), OWNER)
                    return await actual_cancel(pool, oid, owner)

                monkeypatch.setattr(operation_bus, "cancel", concurrent_finish)
                path = f"/api/miniapp/operation/{op_id}/stop_accounts"
                response = await client.post(path, headers=auth(OWNER), json={"account_ids": [11]})
                body = await response.json()
                stored = await pool.fetchrow("SELECT status,finished_at,result,done_items FROM operation_queue WHERE id=$1", op_id)
                assert (stored["status"], stored["finished_at"], json.loads(stored["result"]), stored["done_items"]) == (status, FINISHED, completed, 1)
                assert response.status == 409, (status, body)
                assert "Обновите карточку" in str(body)
                assert body.get("cancelled") is not True
                assert (await client.post(path, headers=auth(OWNER), json={"account_ids": [11]})).status == 409


@pytest.mark.asyncio
async def test_confirmed_stop_is_only_an_ack_and_partial_scope_does_not_cancel(migrated_local_dsn, monkeypatch):
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=3) as pool:
        client, auth = _client(pool, monkeypatch)
        async with client:
            single = await _row(pool)
            multi = await _row(pool, "pending", (11, 12))
            path = f"/api/miniapp/operation/{single}/stop_accounts"
            denied = await client.post(path, headers=auth(OWNER + 1), json={"account_ids": [11]})
            assert denied.status == 409
            untouched = await pool.fetchrow("SELECT status,params,finished_at FROM operation_queue WHERE id=$1", single)
            assert (untouched["status"], json.loads(untouched["params"]), untouched["finished_at"]) == (
                "running", {"account_ids": [11]}, None,
            )
            response = await client.post(path, headers=auth(OWNER), json={"account_ids": [11]})
            body = await response.json()
            assert response.status == 200 and body["cancelled"]
            assert "Запрос на остановку сохранён" in body["message"]
            assert "Подтверждённый итог" in body["message"]
            queued = await pool.fetchrow("SELECT status, finished_at, result FROM operation_queue WHERE id=$1", single)
            assert queued["status"] == "cancelled" and queued["finished_at"] and queued["result"] is None
            response = await client.post(f"/api/miniapp/operation/{multi}/stop_accounts", headers=auth(OWNER), json={"account_ids": [11]})
            body = await response.json()
            assert response.status == 200 and body["stopped"] == [11] and not body["cancelled"]
            assert await pool.fetchval("SELECT status FROM operation_queue WHERE id=$1", multi) == "pending"
