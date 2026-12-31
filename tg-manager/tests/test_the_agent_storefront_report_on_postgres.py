"""Отчёт витрины для ИИ-помощников на НАСТОЯЩЕМ Postgres.

ДАННЫЕ СИНТЕТИЧЕСКИЕ. Замыслы 7, 9 и 14 docs/INTENT.md.
"""
from __future__ import annotations

import asyncio
import json
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(not DSN, reason="нужен живой Postgres")

_ME = 990_998_081
_ALIEN = 990_998_082
ROUTE = "/api/miniapp/sales/agent-deals"


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


async def _clean(pool):
    for uid in (_ME, _ALIEN):
        await pool.execute(
            "DELETE FROM agent_deal_offers WHERE owner_id=$1", uid)


async def _seed(pool):
    await _clean(pool)
    rows = [
        # (owner, caller, status, sealed, list, currency, дней назад)
        (_ME, "agent-1", "claimed", 9_000, 10_000, "USD", 1),
        (_ME, "agent-1", "claimed", 1_000, 1_000, "EUR", 2),
        (_ME, "agent-2", "missed", 5_000, 6_000, "USD", 3),
        (_ME, "agent-2", "sealed", 5_000, 6_000, "USD", 3),
        (_ME, "agent-3", "claimed", 2_000, 2_500, "USD", 200),  # вне окна
        (_ALIEN, "agent-9", "claimed", 99_000, 99_000, "USD", 1),
    ]
    for i, (uid, caller, st, sealed, lst, cur, ago) in enumerate(rows):
        await pool.execute(
            "INSERT INTO agent_deal_offers(token, owner_id, bot_id, product_id, "
            "qty, list_cents, sealed_cents, seal_salt, seal_hash, currency, "
            "caller, status, created_at) VALUES($1,$2,1,1,1,$3,$4,'s','h',$5,$6,$7,"
            "now() - make_interval(days => $8))",
            f"tok-{uid}-{i}", uid, lst, sealed, cur, caller, st, ago)


def test_otchet_schitaet_svoi_iskhody_i_valyuty():
    import asyncpg
    from services import deal_mediator as dm

    async def go():
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        try:
            await _seed(pool)
            data = await dm.owner_report(pool, _ME, days=30)
            await _clean(pool)
            return data
        finally:
            await pool.close()

    d = _run(go())
    # Пятая строка старше окна, шестая — чужая.
    assert d["asks"] == 4 and d["callers"] == 2, d
    assert d["claimed"] == 2 and d["missed"] == 1 and d["sealed"] == 1
    money = {m["currency"]: m for m in d["confirmed_money"]}
    assert money["USD"]["sealed"] == "90.00 USD"
    assert money["USD"]["list"] == "100.00 USD", (
        "рядом с подтверждённой суммой нужен прайс тех же сделок")
    assert money["EUR"]["sealed"] == "10.00 EUR", "валюты не складываются"
    assert "99" not in json.dumps(d, ensure_ascii=False), "чужая сделка не видна"


def test_ruchka_otvechaet_i_otklonyaet_okno(monkeypatch):
    import asyncpg
    from aiohttp import web
    from aiohttp.test_utils import make_mocked_request

    from services import mini_app_api, mini_app_sales
    monkeypatch.setattr(mini_app_api, "_get_uid", lambda r: _ME)

    async def go():
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        try:
            await _seed(pool)
            app = web.Application()
            mini_app_sales.setup_routes(app, pool)
            handler = next(r.handler for r in app.router.routes()
                           if getattr(r.resource, "canonical", "") == ROUTE)
            ok = await handler(make_mocked_request("GET", ROUTE))
            bad = make_mocked_request("GET", ROUTE)
            bad._rel_url = bad.rel_url.with_query({"days": "900"})
            bad_resp = await handler(bad)
            await _clean(pool)
            return ok.status, json.loads(ok.body), bad_resp.status
        finally:
            await pool.close()

    status, body, bad_status = _run(go())
    assert status == 200 and body["ok"] is True and body["days"] == 30
    assert body["asks"] == 4
    assert bad_status == 400, "окно в 900 дней обязано быть отклонено"
