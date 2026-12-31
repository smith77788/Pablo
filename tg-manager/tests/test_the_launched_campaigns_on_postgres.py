"""Список кампаний на НАСТОЯЩЕМ Postgres: прогресс настоящий, чужого нет.

ДАННЫЕ СИНТЕТИЧЕСКИЕ.

Замыслы 5, 6 и 7 docs/INTENT.md.
"""
from __future__ import annotations

import asyncio
import json
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(not DSN, reason="нужен живой Postgres")

_ME = 990_998_051
_ALIEN = 990_998_052
ROUTE = "/api/miniapp/campaigns/launched"


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


async def _seed(pool):
    await _clean(pool)
    ids = {}
    for uid, name, status in ((_ME, "Волна А", "running"),
                              (_ME, "Волна Б", "failed"),
                              (_ALIEN, "ЧУЖАЯ ВОЛНА", "running")):
        ids[name] = await pool.fetchval(
            "INSERT INTO broadcast_campaigns(owner_id, name, spec, status) "
            "VALUES($1,$2,'{}'::jsonb,$3) RETURNING id", uid, name, status)
    # Две операции у «Волны А»: одна идёт, одна сорвалась.
    for st, done, total in (("running", 10, 40), ("failed", 0, 15)):
        op = await pool.fetchval(
            "INSERT INTO operation_queue(owner_id, op_type, status, done_items, "
            "total_items, params) VALUES($1,'broadcast_channels',$2,$3,$4,"
            "'{}'::jsonb) RETURNING id", _ME, st, done, total)
        await pool.execute(
            "INSERT INTO broadcast_campaign_ops(campaign_id, op_id, kind) "
            "VALUES($1,$2,'channels')", ids["Волна А"], op)
    return ids


async def _clean(pool):
    for uid in (_ME, _ALIEN):
        await pool.execute(
            "DELETE FROM broadcast_campaign_ops WHERE campaign_id IN "
            "(SELECT id FROM broadcast_campaigns WHERE owner_id=$1)", uid)
        await pool.execute(
            "DELETE FROM broadcast_campaigns WHERE owner_id=$1", uid)
        await pool.execute("DELETE FROM operation_queue WHERE owner_id=$1", uid)


def test_spisok_pokazyvaet_nastoyashchii_progress():
    import asyncpg
    from services import campaign_hub as ch

    async def go():
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        try:
            await _seed(pool)
            data = await ch.list_campaigns(pool, _ME, limit=20)
            await _clean(pool)
            return data
        finally:
            await pool.close()

    d = _run(go())
    assert d["total"] == 2, d
    assert "ЧУЖАЯ ВОЛНА" not in json.dumps(d, ensure_ascii=False)
    a = next(r for r in d["items"] if r["name"] == "Волна А")
    assert (a["ops"], a["done"], a["total"], a["failed"]) == (2, 10, 55, 1), a
    assert a["words"] == "идёт; сделано 10 из 55, операций 2, сорвалось операций: 1"
    b = next(r for r in d["items"] if r["name"] == "Волна Б")
    assert b["ops"] == 0 and b["words"] == (
        "не запустилась; ни одной операции не поставлено")


def test_ruchka_otdaet_stranitsu_s_itogom(monkeypatch):
    import asyncpg
    from aiohttp import web
    from aiohttp.test_utils import make_mocked_request

    from services import mini_app_api, mini_app_broadcast
    monkeypatch.setattr(mini_app_api, "_get_uid", lambda r: _ME)

    async def go():
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        try:
            await _seed(pool)
            app = web.Application()
            mini_app_broadcast.setup_routes(app, pool)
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
    assert page["has_more"] is True, "страница обязана признаться, что она не вся"
