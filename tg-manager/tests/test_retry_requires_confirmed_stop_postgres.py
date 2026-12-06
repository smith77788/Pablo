"""All ordinary retry surfaces refuse to duplicate an operation still stopping."""
import os
from urllib.parse import urlsplit

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
import asyncpg
import pytest


@pytest.mark.asyncio
@pytest.mark.parametrize("empty", [None, "null"])
async def test_no_retry_before_a_cancelled_source_receipt_is_saved(monkeypatch, empty):
    dsn = os.getenv("INFRAGRAM_TEST_DSN")
    if not dsn:
        pytest.skip("full disposable PostgreSQL required")
    assert urlsplit(dsn).hostname in {"127.0.0.1", "localhost", "::1"}
    from services import mini_app_api, mini_app_operations, operation_bus
    from services.mini_app_auth import make_token

    owner, secret = 9724432, "synthetic-stop-retry-fence"
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: secret)
    auth = {"Authorization": "Bearer " + make_token(owner, secret)}
    async with asyncpg.create_pool(dsn, min_size=1, max_size=3) as pool:
        oid = await pool.fetchval("""
            INSERT INTO operation_queue(owner_id,op_type,status,params,total_items,done_items,finished_at,result)
            VALUES($1,'mass_publish','cancelled','{}',2,1,now(),$2::jsonb) RETURNING id
        """,owner,empty)
        calls = []
        async def forbidden(*args, **kwargs):
            calls.append(args)
            pytest.fail("retry must not submit a job without positive closure evidence")

        monkeypatch.setattr(operation_bus, "submit", forbidden)
        try:
            app=web.Application()
            mini_app_operations.setup_routes(app,pool)
            async with TestClient(TestServer(app)) as client:
                for method, action in (("POST","retry"), ("POST","retry_targets"),
                                       ("POST","clone"), ("GET","editable")):
                    body = {"json": {"edits": {}}} if action == "clone" else {}
                    async with client.request(method,f"/api/miniapp/operation/{oid}/{action}",
                                              headers=auth, **body) as response:
                        assert response.status == 409, (action, await response.text())
                        assert "Остановка ещё не подтверждена" in await response.text()
                for action in (operation_bus.resubmit_one, operation_bus.submit_retry_failed):
                    result = await action(pool,owner,oid)
                    assert not result["ok"] and result["code"]==409
                    assert "Остановка ещё не подтверждена" in result["reason"]
                assert not calls
                async with client.post(f"/api/miniapp/operation/{oid}/retry",headers={
                    "Authorization":"Bearer " + make_token(owner+1,secret)}) as wrong:
                    assert wrong.status == 404 and "Остановка" not in await wrong.text()
            # Prove a persisted receipt only removes this specific prohibition;
            # all pre-existing journal/duplicate/policy guards remain later.
            await pool.execute("""
                UPDATE operation_queue SET result='{"status":"cancelled","summary":"factual receipt"}'
                WHERE id=$1 AND owner_id=$2
            """,oid,owner)
            latest = await pool.fetchrow("""
                SELECT op_type, params, status,
                       (result IS NOT NULL AND result <> 'null'::jsonb) AS stop_confirmed
                FROM operation_queue WHERE id=$1 AND owner_id=$2
            """,oid,owner)
            block = await operation_bus.retry_blocker(pool,oid,latest)
            assert block is None or "Остановка ещё не подтверждена" not in block["reason"]
        finally:
            await pool.execute("DELETE FROM operation_queue WHERE id=$1",oid)
