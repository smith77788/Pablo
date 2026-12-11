"""A durable unknown receipt is not proof that a manual repetition is safe."""
from unittest.mock import AsyncMock

import json

import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from services import mini_app_api, mini_app_operations, operation_bus
from services.mini_app_auth import make_token
from tests.isolated_migrated_pg import migrated_local_dsn

__all__ = ["migrated_local_dsn"]


@pytest.mark.asyncio
@pytest.mark.parametrize(("method","path"), [
    ("POST", "retry"), ("POST", "retry_targets"), ("POST", "clone"), ("GET", "editable"),
])
async def test_manual_derivation_refuses_saved_unknown_before_work(
    migrated_local_dsn, monkeypatch, method, path,
):
    owner, secret = 9724691, "local-unknown-receipt-fixture"
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: secret)
    quota = AsyncMock(side_effect=AssertionError("unknown receipt may not reach admission"))
    monkeypatch.setattr(operation_bus, "_enforce_min_plan", quota)
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=4) as pool:
        oid = await pool.fetchval(
            """INSERT INTO operation_queue(owner_id,op_type,status,params,result,total_items,done_items,finished_at)
               VALUES($1,'mass_publish','failed','{}',
                      '{"status":"failed","journal_unavailable":true}',3,1,now())
               RETURNING id""", owner,
        )
        # A readable error in the remaining log is not proof that this was
        # the only affected target. No path may use it to infer a full retry.
        await pool.execute(
            "INSERT INTO operation_log(op_id,step_num,target,status) VALUES($1,1,'45123','error')",
            oid,
        )
        app = web.Application()
        mini_app_operations.setup_routes(app,pool)
        async with TestClient(TestServer(app)) as client:
            url = f"/api/miniapp/operation/{oid}/{path}"
            for actor, expected in ((owner+1,404),(owner,409)):
                kwargs = {"json":{"edits":{}}} if method == "POST" else {}
                headers = {"Authorization":"Bearer "+make_token(actor,secret)}
                async with client.request(method,url,headers=headers,**kwargs) as response:
                    body = await response.text()
                    assert response.status == expected, (path, body)
                    assert ("Итоги по целям не подтверждены" in body) is (actor==owner)
        quota.assert_not_awaited()
        assert await pool.fetchval("SELECT count(*) FROM operation_queue") == 1


@pytest.mark.asyncio
async def test_scoped_bot_and_final_submit_preflight_refuse_only_durable_boolean_marker(
    migrated_local_dsn, monkeypatch,
):
    owner = 9724692
    quota = AsyncMock(side_effect=AssertionError("unverified path reached local quota sentinel"))
    monkeypatch.setattr(operation_bus, "_enforce_min_plan", quota)
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=4) as pool:
        oid = await pool.fetchval(
            """INSERT INTO operation_queue(owner_id,op_type,status,params,result,total_items,done_items,finished_at)
               VALUES($1,'bulk_seo_apply','failed','{}',
                      '{"status":"failed","journal_unavailable":true}',3,1,now())
               RETURNING id""", owner,
        )
        await pool.execute(
            "INSERT INTO operation_log(op_id,step_num,target,status) VALUES($1,1,'ch#45123','error')",
            oid,
        )
        for handler in (operation_bus.resubmit_one,operation_bus.submit_retry_failed):
            result = await handler(pool,owner,oid)
            assert result["code"] == 409 and not result["ok"]
            assert "Итоги по целям не подтверждены" in result["reason"]
        for ref in ("retry_of_op","cloned_from_op"):
            with pytest.raises(operation_bus.ProjectPublishReviewRequired,match="Итоги по целям не подтверждены"):
                await operation_bus.submit(pool,owner,"bulk_seo_apply",{ref:oid})
        quota.assert_not_awaited()
        assert await pool.fetchval("SELECT count(*) FROM operation_queue") == 1
        for marker in ({"journal_unavailable":"true"}, {"ok":0,"failed":1}, {}):
            await pool.execute("UPDATE operation_queue SET result=$2::jsonb WHERE id=$1",
                               oid,json.dumps(marker))
            current = await pool.fetchrow(
                f"SELECT status, {operation_bus.sql_journal_result_unconfirmed()} AS journal_result_unconfirmed "
                "FROM operation_queue WHERE id=$1", oid,
            )
            assert operation_bus.retry_stop_blocker(current) is None
        # No external send: the positive control uses the real source picker
        # only, and returns the editable branch without enqueuing anything.
        secret = "local-known-marker-control"
        monkeypatch.setattr(mini_app_api,"_bot_token",lambda:secret)
        app = web.Application()
        mini_app_operations.setup_routes(app,pool)
        async with TestClient(TestServer(app)) as client:
            async with client.get(f"/api/miniapp/operation/{oid}/editable",headers={
                "Authorization":"Bearer "+make_token(owner,secret),
            }) as response:
                assert response.status == 200, await response.text()
        assert await pool.fetchval("SELECT count(*) FROM operation_queue") == 1


@pytest.mark.asyncio
async def test_legacy_private_bot_retry_refuses_before_reading_targets(migrated_local_dsn):
    from types import SimpleNamespace

    from bot.handlers.mass_publish import cb_mpub_retry_failed

    owner = 9724693
    callback = SimpleNamespace(
        answer=AsyncMock(), message=SimpleNamespace(edit_text=AsyncMock()),
        from_user=SimpleNamespace(id=owner),
    )
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=3) as pool:
        oid = await pool.fetchval(
            """INSERT INTO operation_queue(owner_id,op_type,status,params,result)
               VALUES($1,'mass_publish','failed','{}','{"journal_unavailable":true}') RETURNING id""",
            owner,
        )

        class OnlySource:
            async def fetchrow(self, sql, sourced, actor):
                assert "owner_id=$2" in sql and (sourced, actor) == (oid, owner)
                return await pool.fetchrow(sql, sourced, actor)

            async def fetch(self, *_):
                pytest.fail("do not use a possibly incomplete journal to derive retry targets")

        await cb_mpub_retry_failed(callback, SimpleNamespace(target_id=oid), OnlySource())
        callback.message.edit_text.assert_awaited_once()
        assert "Итоги по целям не подтверждены" in callback.message.edit_text.await_args.args[0]


@pytest.mark.asyncio
async def test_retry_all_does_not_enqueue_a_committed_unknown_source(migrated_local_dsn, monkeypatch):
    owner = 9724694
    quota = AsyncMock(side_effect=AssertionError("unknown receipt touched quota preflight"))
    monkeypatch.setattr(operation_bus, "_enforce_min_plan", quota)
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=3) as pool:
        oid = await pool.fetchval(
            """INSERT INTO operation_queue(owner_id,op_type,status,params,result)
               VALUES($1,'check_accounts_health','failed','{}','{"journal_unavailable":true}')
               RETURNING id""", owner,
        )
        assert (await operation_bus.resubmit_unfinished(pool,owner))["retried"] == 0
        quota.assert_not_awaited()
        assert await pool.fetchval("SELECT count(*) FROM operation_queue WHERE owner_id=$1",owner) == 1
        assert await pool.fetchval("SELECT status FROM operation_queue WHERE id=$1",oid) == "failed"


@pytest.mark.asyncio
async def test_bulk_unknown_outcome_reports_correct_blocker_without_deriving_targets(
    migrated_local_dsn, monkeypatch,
):
    owner, secret = 9724695, "local-bulk-unknown-receipt"
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: secret)
    quota = AsyncMock(side_effect=AssertionError("unknown receipt reached quota"))
    target_count = AsyncMock(side_effect=AssertionError("unknown receipt reached derivation"))
    monkeypatch.setattr(operation_bus, "_enforce_min_plan", quota)
    monkeypatch.setattr(operation_bus, "_retry_total_items", target_count)
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=4) as pool:
        await pool.execute(
            """INSERT INTO operation_queue(owner_id,op_type,status,params,result)
               VALUES($1,'check_accounts_health','failed','{}','{"journal_unavailable":true}')""",
            owner,
        )
        app = web.Application()
        mini_app_operations.setup_routes(app,pool)
        async with TestClient(TestServer(app)) as client:
            for actor, status in ((owner, 409), (owner+1, 200)):
                async with client.post("/api/miniapp/operations/retry_failed", headers={
                    "Authorization": "Bearer " + make_token(actor, secret),
                }) as response:
                    detail = await response.text()
                    assert response.status == status, detail
                    assert ("Итоги по целям не подтверждены" in detail) is (actor == owner), detail
                    assert "предпросмотр" not in detail, detail
        current = await operation_bus.resubmit_unfinished(pool,owner)
        assert current["retried"] == 0 and current["journal_review_required"] == 1
        assert current["skipped"] == 1
        other = await operation_bus.resubmit_unfinished(pool,owner+1)
        assert other["journal_review_required"] == 0
        assert await pool.fetchval("SELECT count(*) FROM operation_queue") == 1
    quota.assert_not_awaited()
    target_count.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("surface", ["dashboard", "queue"])
@pytest.mark.parametrize("retried", [0, 1])
async def test_bulk_bot_review_count_reaches_owner(monkeypatch, surface, retried):
    from types import SimpleNamespace

    from bot.handlers import botmother_menu, mass_ops

    actor = 9724696
    callback = SimpleNamespace(answer=AsyncMock(), from_user=SimpleNamespace(id=actor))
    pool = object()
    submit = AsyncMock(return_value={
        "retried": retried, "skipped": 2, "journal_review_required": 2,
    })
    monkeypatch.setattr(operation_bus, "resubmit_unfinished", submit)
    rerender = AsyncMock()
    if surface == "dashboard":
        monkeypatch.setattr(botmother_menu, "cb_ops_dashboard", rerender)
        await botmother_menu.cb_ops_retry_all_failed(callback, pool)
    else:
        monkeypatch.setattr(mass_ops, "cb_queue", rerender)
        await mass_ops.cb_retry_all_failed(callback, object(), pool)
    submit.assert_awaited_once_with(pool, actor)
    callback.answer.assert_awaited_once()
    message = callback.answer.await_args.args[0]
    assert "Итоги по целям не подтверждены" in message
    if retried:
        assert "не подтверждены: 2" in message
        rerender.assert_awaited_once()
    else:
        assert "Повтор не запущен" in message
        rerender.assert_not_awaited()
