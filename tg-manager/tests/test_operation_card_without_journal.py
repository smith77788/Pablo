"""Fallback must read trusted queue state even when PostgreSQL refuses the journal."""
from datetime import UTC, datetime
import json
import os
from urllib.parse import urlsplit

import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from services import mini_app_api, mini_app_operations, op_screen
from services.mini_app_auth import make_token


@pytest.mark.asyncio
async def test_card_retains_owner_receipt_without_operation_log(monkeypatch):
    dsn = os.getenv("INFRAGRAM_TEST_DSN")
    if not dsn:
        pytest.skip("disposable PostgreSQL required")
    assert urlsplit(dsn).hostname in {"127.0.0.1", "::1", "localhost"}
    owner, other = 7983104001, 7983104002
    secret = "1:synthetic-journal-outage-no-network"
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: secret)
    own = {"Authorization": "Bearer " + make_token(owner, secret)}
    foreign = {"Authorization": "Bearer " + make_token(other, secret)}
    receipt = dict(posts=0, bot_posts=0, joins=0, views=0, chat=0, checked=0,
                   post_fail=0, lost=0, selection={"channel_group": 0, "bot": 0},
                   private="not-in-json")
    conn = await asyncpg.connect(dsn)
    try:
        await conn.execute("CREATE ROLE card_queue_read_test")
        await conn.execute("GRANT SELECT ON operation_queue, tg_accounts TO card_queue_read_test")
        row_id = await conn.fetchval(
            "INSERT INTO operation_queue(owner_id,op_type,status,result) "
            "VALUES($1,'farm_tend','done',$2::jsonb) RETURNING id",
            owner, json.dumps(receipt))
        failed_id = await conn.fetchval(
            "INSERT INTO operation_queue(owner_id,op_type,status,total_items,done_items) "
            "VALUES($1,'mass_publish','failed',3,1) RETURNING id", owner)
        app = web.Application()
        mini_app_operations.setup_routes(app, conn)
        async with TestClient(TestServer(app)) as client:
            path = f"/api/miniapp/operation/{row_id}"
            resp = await client.get(path, headers=own)
            healthy = await resp.json()
            assert resp.status == 200 and healthy["err_cnt"] == 0
            assert healthy["targets"] is not None
            await conn.execute("SET ROLE card_queue_read_test")
            assert await conn.fetchval("SELECT has_table_privilege('operation_log','SELECT')") is False
            resp = await client.get(path, headers=own)
            saved = await resp.json()
            assert resp.status == 200, saved
            assert saved["journal_unavailable"] is True
            assert saved["targets"] is None and saved["err_cnt"] is None
            assert "last_event" not in saved and "_result" not in saved
            assert saved["retry_targets_ok"] is False
            assert "Обновите карточку" in saved["screen"]["params_policy"]
            assert "not-in-json" not in repr(saved)
            lines = saved["screen"]["outcome"]["lines"]
            assert any("В выборку" in line for line in lines)
            assert any("Журнал по целям временно недоступен" in line for line in lines)
            assert (await client.get(path, headers=foreign)).status == 404
            assert (await client.get(path)).status == 401
            failed_path = f"/api/miniapp/operation/{failed_id}"
            resp = await client.get(failed_path, headers=own)
            failed = await resp.json()
            assert resp.status == 200 and failed["lifecycle"] == "failed"
            assert not any(action["fn"] == "retryOp" for action in failed["quick_actions"])
            await conn.execute("RESET ROLE")
            resp = await client.get(failed_path, headers=own)
            failed = await resp.json()
            assert any(action["fn"] == "retryOp" for action in failed["quick_actions"])
            resp = await client.get(path, headers=own)
            again = await resp.json()
            assert resp.status == 200 and again["err_cnt"] == 0
            assert not again.get("journal_unavailable")
            await conn.execute("REVOKE SELECT ON operation_queue FROM card_queue_read_test")
            await conn.execute("SET ROLE card_queue_read_test")
            assert (await client.get(path, headers=own)).status == 503
            await conn.execute("RESET ROLE")
        await conn.execute("DELETE FROM operation_queue WHERE id IN ($1, $2)", row_id, failed_id)
        await conn.execute("REVOKE SELECT ON tg_accounts FROM card_queue_read_test")
        await conn.execute("DROP ROLE card_queue_read_test")
    finally:
        await conn.close()


def test_degraded_guard_keeps_safety_facts_without_suggesting_a_replay():
    now = datetime(2026, 12, 9, tzinfo=UTC)
    detail = {"lifecycle": "running", "executors": [{"floods": 3}],
              "journal_unavailable": True}
    assert op_screen.guard(detail, now)["advice"] is None
    healthy = dict(detail, journal_unavailable=False)
    assert op_screen.guard(healthy, now)["advice"]["action"] == "reduce"
