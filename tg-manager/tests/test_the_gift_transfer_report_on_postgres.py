"""Отчёты о переносе подарков на НАСТОЯЩЕМ Postgres.

ДАННЫЕ СИНТЕТИЧЕСКИЕ. Замыслы 2, 7 и 8 docs/INTENT.md.
"""
from __future__ import annotations

import asyncio
import json
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(not DSN, reason="нужен живой Postgres")

_ME = 990_998_071
_ALIEN = 990_998_072
ROUTE = "/api/miniapp/gifts/reports"


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


async def _clean(pool):
    for uid in (_ME, _ALIEN):
        await pool.execute(
            "DELETE FROM gift_transfer_reports WHERE owner_id=$1", uid)
        await pool.execute(
            "DELETE FROM gift_transfer_plans WHERE owner_id=$1", uid)


async def _plan(pool, owner_id: int) -> int:
    """План переноса: на отчёте висит внешний ключ, без плана его не вставить."""
    await pool.execute(
        "INSERT INTO platform_users(user_id) VALUES($1) ON CONFLICT DO NOTHING",
        owner_id)
    return await pool.fetchval(
        "INSERT INTO gift_transfer_plans(owner_id, payment_source, status) "
        "VALUES($1,'stars','done') RETURNING id", owner_id)


async def _seed(pool):
    await _clean(pool)
    p_bad = await _plan(pool, _ME)
    p_ok = await _plan(pool, _ME)
    p_alien = await _plan(pool, _ALIEN)
    await pool.execute(
        "INSERT INTO gift_transfer_reports(plan_id, owner_id, total_selected, "
        "transferred, failed, total_cost, accounts_used, recipient_username, "
        "error_summary, next_actions, completed_at) "
        "VALUES($4,$1,4,1,3,100,2,'friend',$2::jsonb,$3::jsonb, now())",
        _ME,
        json.dumps({"flood_wait": [{"gift_id": 1}],
                    "transfer_forbidden": [{"gift_id": 2}, {"gift_id": 3}]}),
        json.dumps([{"action": "retry", "count": 3,
                     "description": "Retry 3 failed transfers"}]),
        p_bad)
    await pool.execute(
        "INSERT INTO gift_transfer_reports(plan_id, owner_id, total_selected, "
        "transferred) VALUES($2,$1,2,2)", _ME, p_ok)
    await pool.execute(
        "INSERT INTO gift_transfer_reports(plan_id, owner_id, total_selected, "
        "transferred, recipient_username) VALUES($2,$1,9,9,'ЧУЖОЙ')",
        _ALIEN, p_alien)
    return p_bad


def test_otchet_chitaetsya_po_russki_i_tolko_svoi():
    import asyncpg
    from services import gift_report as gr

    async def go():
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        try:
            p_bad = await _seed(pool)
            data = await gr.reports_for_owner(pool, _ME, limit=20)
            await _clean(pool)
            return p_bad, data
        finally:
            await pool.close()

    p_bad, d = _run(go())
    assert d["total"] == 2, d
    assert "ЧУЖОЙ" not in json.dumps(d, ensure_ascii=False)
    assert "Retry" not in json.dumps(d, ensure_ascii=False), (
        "английский текст из базы не должен доходить до владельца")
    bad = next(r for r in d["items"] if r["plan_id"] == p_bad)
    assert bad["words"] == "перенесено 1 из 4; сорвалось 3; потрачено звёзд 100"
    assert bad["errors"][0] == {
        "reason": "Telegram запретил перенос этого подарка", "count": 2}
    assert bad["next_actions"] == ["Повторить сорвавшиеся переносы: 3"]


def test_ruchka_otdaet_stranitsu_s_itogom(monkeypatch):
    import asyncpg
    from aiohttp import web
    from aiohttp.test_utils import make_mocked_request

    from services import mini_app_api, mini_app_stars
    monkeypatch.setattr(mini_app_api, "_get_uid", lambda r: _ME)

    async def go():
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        try:
            await _seed(pool)
            app = web.Application()
            mini_app_stars.setup_routes(app, pool)
            handler = next(r.handler for r in app.router.routes()
                           if getattr(r.resource, "canonical", "") == ROUTE)
            req = make_mocked_request("GET", ROUTE)
            req._rel_url = req.rel_url.with_query({"limit": "1"})
            resp = await handler(req)
            await _clean(pool)
            return resp.status, json.loads(resp.body)
        finally:
            await pool.close()

    status, page = _run(go())
    assert status == 200 and page["ok"] is True
    assert len(page["items"]) == 1 and page["total"] == 2
    assert page["has_more"] is True
