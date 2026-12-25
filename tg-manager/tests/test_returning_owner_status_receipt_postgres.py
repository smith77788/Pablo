"""Returning status writes must not report success after a rejected database write."""
import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from services import mini_app_api, mini_app_operations, mini_app_instagram_campaigns, op_owner_controls
from services.instagram_campaign import control_campaign
from services.mini_app_auth import make_token
from tests.isolated_migrated_pg import migrated_local_dsn  # noqa: F401


@pytest.mark.asyncio
@pytest.mark.parametrize("action, status, op_type",
                         [("pause", "pending", "check_accounts_health"),
                          ("resume", "paused", "check_accounts_health"),
                          ("approve", "waiting_approval", "check_accounts_health"),
                          ("campaign", "pending", "instagram_campaign")])
async def test_returning_owner_write_does_not_acknowledge_rejected_update(migrated_local_dsn, monkeypatch,
                                                                         action, status, op_type):
    secret, owner = "synthetic-receipt-failure", 918271
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: secret)
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=3) as pool:
        oid = await pool.fetchval(
            "INSERT INTO operation_queue(owner_id,op_type,status,params,requires_approval,total_items,done_items) "
            "VALUES($1,$2,$3,'{}',$4,5,1) RETURNING id", owner, op_type, status, action == "approve")
        before = dict(await pool.fetchrow("SELECT * FROM operation_queue WHERE id=$1", oid))
        await pool.execute("""CREATE FUNCTION reject_owner_status_write() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN RAISE EXCEPTION 'synthetic rejected status write'; END; $$;
            CREATE TRIGGER reject_owner_status_write BEFORE UPDATE ON operation_queue
            FOR EACH ROW EXECUTE FUNCTION reject_owner_status_write();""")
        with pytest.raises(asyncpg.PostgresError, match="synthetic rejected status write"):
            if action == "campaign":
                await control_campaign(pool, owner, oid, "pause", "pending", False)
            else:
                await getattr(op_owner_controls, action)(pool, oid, owner)
        assert dict(await pool.fetchrow("SELECT * FROM operation_queue WHERE id=$1", oid)) == before
        if action != "approve":
            app = web.Application()
            if action == "campaign":
                mini_app_instagram_campaigns.setup_routes(app, pool)
                route = "/api/miniapp/instagram/campaigns/control"
                kwargs = {"json": {"op_id": oid, "action": "pause", "expected_status": "pending"}}
            else:
                mini_app_operations.setup_routes(app, pool)
                route = f"/api/miniapp/operation/{oid}/{action}"
                kwargs = {}
            async with TestClient(TestServer(app)) as client:
                r = await client.post(route, headers={"Authorization": "Bearer " + make_token(owner, secret)}, **kwargs)
                assert r.status == 500
                assert (await r.json()).get("ok") is not True
            assert dict(await pool.fetchrow("SELECT * FROM operation_queue WHERE id=$1", oid)) == before
