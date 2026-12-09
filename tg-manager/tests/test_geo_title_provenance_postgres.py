"""Verify saved, sent, and locally displayed Geo titles without Telegram."""
import asyncio
import os
from unittest.mock import AsyncMock

import asyncpg
import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN")
pytestmark = pytest.mark.skipif(not DSN, reason="requires disposable PostgreSQL")


def test_geo_records_confirmed_title_without_rewriting_owner_request(monkeypatch):
    from database import db
    from services import account_manager, op_worker, resource_selector, session_simulator

    def forbidden(*args, **kwargs):
        pytest.fail("unexpected Telegram transport")

    monkeypatch.setattr(account_manager, "_make_client", forbidden)
    monkeypatch.setattr(account_manager, "post_to_channel", forbidden)
    monkeypatch.setattr(account_manager, "set_channel_username", forbidden)
    monkeypatch.setattr(op_worker, "_is_cancelled", AsyncMock(return_value=False))
    monkeypatch.setattr(op_worker._infra_mem, "is_account_quarantined", AsyncMock(return_value=False))
    monkeypatch.setattr(op_worker, "release_accounts", AsyncMock())
    monkeypatch.setattr(session_simulator, "typing_delay", AsyncMock())

    async def run():
        owner = 9123999
        async with asyncpg.create_pool(DSN, min_size=2, max_size=6) as pool:
            await pool.execute("INSERT INTO platform_users(user_id) VALUES($1)", owner)
            account = await pool.fetchval(
                "INSERT INTO tg_accounts(owner_id,phone,session_str) VALUES($1,'fixture:title','fixture') RETURNING id",
                owner,
            )
            monkeypatch.setattr(op_worker, "try_claim_accounts", AsyncMock(return_value=[account]))
            monkeypatch.setattr(resource_selector, "select_all_active", AsyncMock(return_value=[
                {"id": account, "phone": "fixture", "session_str": "fixture", "trust_score": .9}]))
            for i, (requested, reported) in enumerate([
                ("Community Notes · North", {"title": "Community Notes: North"}),
                ("Community Notes · South", {}),
            ]):
                asset_id = 9400000 + i
                plan = await db.create_global_presence_plan(
                    pool, owner, "channel", requested, None, {"rollout_key": f"title-{i}"},
                    {"account_ids": [account]}, status="pending")
                await db.create_global_presence_targets(pool, plan, [
                    {"planned_name": requested, "selected_account_id": account, "city": ["North", "South"][i]}])
                op = await pool.fetchval("""
                    INSERT INTO operation_queue(owner_id,op_type,status,params,total_items)
                    VALUES($1,'global_presence_channel','running','{}',1) RETURNING id
                """, owner)
                fake = AsyncMock(return_value={"channel_id": asset_id, **reported})
                monkeypatch.setattr(account_manager, "create_channel", fake)
                result = await op_worker._exec_global_presence_channel(
                    pool, None, op, owner, {"plan_id": plan, "geo_series_private": True})
                assert result["status"] == "done"
                fake.assert_awaited_once()
                assert fake.await_args.args[1] == requested
                assert await pool.fetchval(
                    "SELECT planned_name FROM global_presence_targets WHERE plan_id=$1", plan) == requested
                expected = reported.get("title", requested)
                assert await pool.fetchval(
                    "SELECT title FROM managed_channels WHERE owner_id=$1 AND channel_id=$2", owner, asset_id) == expected
                journal = await pool.fetchrow(
                    "SELECT target,message FROM operation_log WHERE op_id=$1 AND status='ok'", op)
                assert journal["target"].endswith(" → " + expected)
                assert ("название из ответа Telegram" in journal["message"]) == bool(reported)
                assert ("название из запроса" in journal["message"]) == (not reported)

    asyncio.run(run())


def test_duplicate_title_warning_counts_exact_names_across_pages_for_owner(monkeypatch):
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer

    from services import mini_app_presence
    from services.mini_app_auth import make_token

    owner, outsider, secret = 9123997, 9123998, "1:fixture-title-warning"
    for key in ("BOT_TOKEN", "MANAGER_BOT_TOKEN"):
        monkeypatch.setenv(key, secret)

    async def run():
        async with asyncpg.create_pool(DSN) as pool:
            await pool.execute("INSERT INTO platform_users(user_id) VALUES($1),($2)", owner, outsider)
            plan = await pool.fetchval(
                "INSERT INTO global_presence_plans(owner_id,asset_type,name_pattern) VALUES($1,'channel','Fixture') RETURNING id",
                owner)
            await pool.execute("""
                INSERT INTO global_presence_targets(plan_id,planned_name,city)
                VALUES($1,'Community Notes · North','A'),
                      ($1,'Community Notes · North','B'),
                      ($1,'Community Notes · South','C'),
                      ($1,'Community Notes · NortH','D')
            """, plan)
            app = web.Application()
            mini_app_presence.setup_routes(app, pool)
            async with TestClient(TestServer(app)) as client:
                url = f"/api/miniapp/global_presence/{plan}?limit=1&q=South"
                r = await client.get(url, headers={"Authorization": "Bearer " + make_token(owner, secret)})
                assert r.status == 200
                data = await r.json()
                assert data["targets_total"] == 1
                assert data["dressing"]["duplicate_title_extras"] == 1
                r = await client.get(url, headers={"Authorization": "Bearer " + make_token(outsider, secret)})
                assert r.status == 404

    asyncio.run(run())
