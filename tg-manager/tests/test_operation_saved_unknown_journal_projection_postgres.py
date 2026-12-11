"""Signed Mini App projections distinguish stored uncertainty from empty receipts."""
import json

import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from tests.isolated_migrated_pg import migrated_local_dsn  # noqa: F401

OWNER = 9762142


@pytest.mark.asyncio
@pytest.mark.parametrize("view", ["detail", "live", "list"])
async def test_saved_unknown_is_not_presented_as_confirmed_empty_journal(
    monkeypatch, migrated_local_dsn, view,
):
    from services import mini_app_api, mini_app_operations
    from services.mini_app_auth import make_token

    secret = "synthetic-operation-saved-journal"
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: secret)

    def auth(owner):
        return {"Authorization": "Bearer " + make_token(owner, secret)}

    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=3) as pool:
        fixtures = [
            (OWNER, "failed", {"journal_unavailable": True, "summary": "Итог не подтверждён"}),
            (OWNER, "failed", {"ok": 0, "failed": 0}),
            (OWNER, "failed", None),
            (OWNER, "failed", {"journal_unavailable": "true"}),
            (OWNER, "done", {"journal_unavailable": True, "ok": 0}),
            (OWNER + 1, "failed", {"journal_unavailable": True}),
        ]
        ids = [
            await pool.fetchval(
                """INSERT INTO operation_queue(owner_id,op_type,status,params,total_items,
                                               done_items,finished_at,result)
                   VALUES($1,'check_owned_restrictions',$2,'{}',3,0,now(),$3::jsonb)
                   RETURNING id""",
                owner, status, json.dumps(result) if result is not None else None,
            )
            for owner, status, result in fixtures
        ]
        # A later local journal read can succeed while the saved whole
        # receipt is still unconfirmed. Do not promote an observed target.
        await pool.execute(
            "INSERT INTO operation_log(op_id,step_num,target,status) VALUES($1,1,'fixture','error')",
            ids[0],
        )
        app = web.Application()
        mini_app_operations.setup_routes(app, pool)
        async with TestClient(TestServer(app)) as client:
            if view == "list":
                async with client.get("/api/miniapp/operations", headers=auth(OWNER)) as response:
                    assert response.status == 200, await response.text()
                    payload = (await response.json())["operations"]
                by_id = {row["id"]: row for row in payload}
                assert set(by_id) == set(ids[:-1])
                rows = [by_id[oid] for oid in ids[:-1]]
            else:
                async def read(oid, owner=OWNER):
                    suffix = "?view=live" if view == "live" else ""
                    async with client.get(
                        f"/api/miniapp/operation/{oid}{suffix}", headers=auth(owner),
                    ) as response:
                        return response.status, await response.json()

                assert await read(ids[0], OWNER + 1) == await read(ids[-1])
                assert (await read(ids[-1]))[0] == 404
                pairs = [await read(oid) for oid in ids[:-1]]
                assert all(code == 200 for code, _ in pairs)
                rows = [row for _, row in pairs]

            assert rows[0]["status"] == "failed" and rows[0]["done_items"] == 0
            assert rows[0]["journal_unavailable"] is True
            assert "_saved_journal_unknown" not in rows[0]
            if view != "list":
                assert rows[0]["targets"] is None
                assert all(isinstance(row["targets"], dict) for row in rows[1:])
            if view != "live":
                assert rows[0]["err_cnt"] is None and rows[0]["retry_targets_ok"] is False
                assert rows[1]["err_cnt"] == 0
            if view == "detail":
                assert not any(action["fn"] == "retryOp" for action in rows[0]["quick_actions"])
                assert rows[0]["summary"] == "Итог не подтверждён"
            assert all(row.get("journal_unavailable") is not True for row in rows[1:])


@pytest.mark.asyncio
@pytest.mark.parametrize("view", ["detail", "live", "list"])
async def test_cancelled_pruned_receipt_is_only_an_owned_unknown_projection(
    monkeypatch, migrated_local_dsn, view,
):
    from services import mini_app_api, mini_app_operations
    from services.mini_app_auth import make_token

    secret = "synthetic-cancel-expiry-projection"
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: secret)

    def auth(owner):
        return {"Authorization": "Bearer " + make_token(owner, secret)}

    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=3) as pool:
        async def make(owner, *, pruned=False, result=None):
            return await pool.fetchval(
                """INSERT INTO operation_queue(owner_id,op_type,status,params,total_items,
                                               done_items,finished_at,result,journal_pruned)
                   VALUES($1,'check_owned_restrictions','cancelled','{}',3,2,now(),$2::jsonb,$3)
                   RETURNING id""",
                owner, result, pruned,
            )

        expired = await make(OWNER, pruned=True)
        expired_json_null = await make(OWNER, pruned=True, result="null")
        fresh = await make(OWNER)
        final = await make(OWNER, pruned=True, result='{"status":"cancelled","ok":2}')
        foreign = await make(OWNER + 1, pruned=True)
        await pool.execute(
            """INSERT INTO operation_log(op_id,step_num,target,status)
               VALUES($1,1,'retained-fragment','error')""",
            expired,
        )
        app = web.Application()
        mini_app_operations.setup_routes(app, pool)
        owned = [expired, expired_json_null, fresh, final]
        async with TestClient(TestServer(app)) as client:
            if view == "list":
                async with client.get("/api/miniapp/operations", headers=auth(OWNER)) as response:
                    assert response.status == 200, await response.text()
                    data = {row["id"]: row for row in (await response.json())["operations"]}
                    assert set(data) == set(owned)
            else:
                suffix = "?view=live" if view == "live" else ""
                data = {}
                for oid in [*owned, foreign]:
                    async with client.get(f"/api/miniapp/operation/{oid}{suffix}", headers=auth(OWNER)) as response:
                        assert response.status == (404 if oid == foreign else 200), await response.text()
                        if oid != foreign:
                            data[oid] = await response.json()

            for oid in (expired, expired_json_null):
                row = data[oid]
                assert row["status"] == "cancelled" and row["lifecycle"] == "stopping"
                assert row["done_items"] == 2
                assert row.get("journal_unavailable") is True and row.get("cancel_journal_expired") is True
                assert "_cancel_journal_expired" not in row and "_saved_journal_unknown" not in row
                assert "retained-fragment" not in json.dumps(row)
                if view != "live":
                    assert row["err_cnt"] is None and row["retry_targets_ok"] is False
                if view != "list":
                    assert row["targets"] is None and row.get("last_event") is None
                if view == "detail":
                    assert not any(a["fn"] == "retryOp" for a in row["quick_actions"])
            assert all(data[oid].get("cancel_journal_expired") is not True for oid in (fresh, final))
        # Read paths cannot create a durable result or relax a retry fence.
        assert await pool.fetchval("SELECT result FROM operation_queue WHERE id=$1", expired) is None
        assert await pool.fetchval("SELECT result::text FROM operation_queue WHERE id=$1", expired_json_null) == "null"
