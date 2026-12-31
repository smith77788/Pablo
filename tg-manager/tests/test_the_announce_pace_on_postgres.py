"""Предпросмотр объявления на НАСТОЯЩЕМ Postgres.

ДАННЫЕ СИНТЕТИЧЕСКИЕ: ни одного сообщения никуда не уходит.

Замыслы 2, 7 и 8 docs/INTENT.md.
"""
from __future__ import annotations

import asyncio
import json
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(not DSN, reason="нужен живой Postgres")

_ME = 990_998_091
ROUTE = "/api/miniapp/groups/announce/preview"


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


async def _clean(pool):
    await pool.execute("DELETE FROM managed_channels WHERE owner_id=$1", _ME)
    await pool.execute("DELETE FROM tg_accounts WHERE owner_id=$1", _ME)


async def _seed(pool, groups: int = 40) -> int:
    await _clean(pool)
    acc = await pool.fetchval(
        "INSERT INTO tg_accounts(owner_id, phone, session_str, is_active) "
        "VALUES($1,'+79990000091','ENC:sintet',TRUE) RETURNING id", _ME)
    for i in range(groups):
        await pool.execute(
            "INSERT INTO managed_channels(owner_id, acc_id, channel_id, title, type) "
            "VALUES($1,$2,$3,$4,'megagroup')", _ME, acc, -1_009_990_900 - i,
            f"Группа {i:02d}")
    # Канал того же аккаунта в счёт групп попадать не должен.
    await pool.execute(
        "INSERT INTO managed_channels(owner_id, acc_id, channel_id, title, type) "
        "VALUES($1,$2,$3,'Канал','channel')", _ME, acc, -1_009_990_800)
    return acc


def _call(monkeypatch, body: dict) -> tuple[int, dict]:
    import asyncpg
    from aiohttp import web
    from aiohttp.test_utils import make_mocked_request

    from services import mini_app_api
    monkeypatch.setattr(mini_app_api, "_get_uid", lambda r: _ME)

    async def go():
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        try:
            acc = await _seed(pool)
            app = web.Application()
            mini_app_api.setup_routes(app, pool)
            handler = next(r.handler for r in app.router.routes()
                           if getattr(r.resource, "canonical", "") == ROUTE)
            payload = dict(body)
            payload.setdefault("acc_id", acc)
            req = make_mocked_request(
                "POST", ROUTE, payload=None,
                headers={"Content-Type": "application/json"})

            async def _json():
                return payload
            req.json = _json
            resp = await handler(req)
            await _clean(pool)
            return resp.status, json.loads(resp.body)
        finally:
            await pool.close()

    return _run(go())


def test_schitayutsya_tolko_gruppy_i_tolko_etogo_akkaunta(monkeypatch):
    status, d = _call(monkeypatch, {})
    assert status == 200 and d["ok"] is True
    assert d["total"] == 40, "канал в объявление по группам не попадает"
    assert d["cap"] == 30 and d["today"] == 30 and d["rest"] == 10
    assert d["days"] == 2
    assert "сегодня уйдёт в 30 из 40" in d["words"]
    assert d["account_ready"] is True
    assert len(d["sample"]) == 10, "десять имён — чтобы видеть, куда уйдёт"


def test_svoi_potolok_menyaet_plan(monkeypatch):
    status, d = _call(monkeypatch, {"per_day": 10})
    assert status == 200 and d["cap"] == 10
    assert d["today"] == 10 and d["rest"] == 30 and d["days"] == 4


def test_potolok_vyshe_servernogo_ne_prinimaetsya(monkeypatch):
    status, d = _call(monkeypatch, {"per_day": 5000})
    assert status == 200
    assert d["cap"] == d["cap_max"], "серверный предел обойти нельзя"


def test_chuzhoi_akkaunt_ne_otkryvaetsya(monkeypatch):
    status, d = _call(monkeypatch, {"acc_id": 987_654_321})
    assert status == 404, d
