"""Фильтры реального журнала операций не теряют известные карточке исходы."""
import os

import pytest

from services import op_status

DSN = os.getenv("INFRAGRAM_TEST_DSN")
pytestmark = pytest.mark.skipif(not DSN, reason="нужен тестовый PostgreSQL")
OWNER = 96122241
STRANGER = OWNER + 1
AUDIT = "/api/miniapp/audit"
CASES = (
    ("ok", ("done",), ("ok", "done", "success", "SENT")),
    ("failed", ("failed",), ("failed", "error", "fail", "timeout")),
    ("skipped", ("skipped", "deferred"), ("skipped", "deferred", "skip", "retry", "flood")),
)
NEUTRAL = ("started", "info", "partial", "reconcile", "unknown_status")
ALL = tuple(status for _, _, statuses in CASES for status in statuses) + NEUTRAL


@pytest.mark.asyncio
@pytest.mark.parametrize(("verdict", "target_states", "statuses"), CASES)
async def test_audit_verdict_matches_card_before_search_and_pagination(
        monkeypatch, verdict, target_states, statuses):
    import asyncpg
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer

    from services import mini_app_api
    from services.mini_app_auth import make_token

    key = "synthetic-operation-audit-verdict-signing"
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: key)
    auth = {"Authorization": "Bearer " + make_token(OWNER, key)}
    async with asyncpg.create_pool(DSN, min_size=1, max_size=2) as pool:
        op_ids = []
        try:
            for uid in (OWNER, STRANGER):
                op_id = await pool.fetchval(
                    """INSERT INTO operation_queue(owner_id, op_type, status, total_items, done_items)
                       VALUES ($1, 'mass_check', 'failed', $2, $2) RETURNING id""",
                    uid, len(ALL))
                op_ids.append(op_id)
                await pool.executemany(
                    """INSERT INTO operation_log(op_id,step_num,status,target,created_at)
                       VALUES ($1,$2,$3,$4, now() - make_interval(days => $5))""",
                    [(op_id, i, status, f"fixture-verdict-{uid}-{status}", 0)
                     for i, status in enumerate(ALL)]
                    + [(op_id, 100, statuses[0], "fixture-verdict-expired", 8),
                       (op_id, 101, statuses[0], "different target", 0)])
            app = web.Application()
            mini_app_api.setup_routes(app, pool)
            app.on_startup.clear()
            async with TestClient(TestServer(app)) as client:
                async def fetch(**params):
                    response = await client.get(AUDIT, params=params, headers=auth)
                    assert response.status == 200
                    return await response.json()

                full = await fetch(q="fixture-verdict")
                assert full["page"]["total"] == len(ALL)
                assert {e["status"] for e in full["entries"]} == set(ALL)
                for offset in range(0, len(statuses), 2):
                    page = await fetch(q="fixture-verdict", verdict=verdict, limit=2, offset=offset)
                    detail = op_status.target_breakdown(dict.fromkeys(ALL, 1), len(ALL), "failed")
                    detail_total = sum(s["n"] for s in detail["states"] if s["key"] in target_states)
                    assert page["page"]["total"] == detail_total == len(statuses)
                    assert [e["status"] for e in page["entries"]] == list(reversed(statuses))[offset:offset + 2]
                    assert {e["owner_id"] for e in page["entries"]} == {OWNER}
                    assert page["page"]["has_more"] is (offset + 2 < len(statuses))

                assert (await client.get(AUDIT)).status == 401
                assert (await client.get(AUDIT, params={"verdict": "partial"}, headers=auth)).status == 400
        finally:
            await pool.execute("DELETE FROM operation_queue WHERE id = ANY($1::bigint[])", op_ids)
