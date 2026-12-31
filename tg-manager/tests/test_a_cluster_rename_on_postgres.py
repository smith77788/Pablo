"""Переименование и слияние кластеров через настоящий маршрут и Postgres.

ДАННЫЕ СИНТЕТИЧЕСКИЕ, токены ботов — не настоящие. Замыслы 1, 8 и 10.
"""
from __future__ import annotations

import asyncio
import json
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(not DSN, reason="нужен живой Postgres")

_ME = 990_998_501
_ALIEN = 990_998_502
_BOTS = (990_998_911, 990_998_912)
_MARKER = "/api/miniapp/cluster/{name}/rename"


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def _handler(app):
    for r in app.router.routes():
        if r.resource.canonical == _MARKER and r.method == "POST":
            return r.handler
    raise AssertionError(_MARKER + " не зарегистрирован")


async def _call(handler, name, body):
    from aiohttp.test_utils import make_mocked_request
    req = make_mocked_request("POST", f"/api/miniapp/cluster/{name}/rename")
    req.match_info["name"] = name

    async def _json():
        return body

    req.json = _json
    resp = await handler(req)
    return resp.status, json.loads(resp.body.decode())


async def _clean(pool):
    await pool.execute(
        "DELETE FROM managed_bots WHERE bot_id = ANY($1::bigint[])", list(_BOTS))
    await pool.execute(
        "DELETE FROM clusters WHERE owner_id = ANY($1::bigint[])", [_ME, _ALIEN])


def test_pereimenovanie_i_sliyanie(monkeypatch):
    import asyncpg
    from aiohttp import web

    import services.mini_app_api as api_mod
    from services import mini_app_clusters as mod

    monkeypatch.setattr(api_mod, "_get_uid", lambda _r: _ME)

    async def go():
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        try:
            await _clean(pool)
            for name in ("старое", "уже есть"):
                await pool.execute(
                    "INSERT INTO clusters(owner_id, name) VALUES($1,$2) "
                    "ON CONFLICT DO NOTHING", _ME, name)
            # Чужой кластер с тем же именем не должен ни найтись, ни уехать.
            await pool.execute(
                "INSERT INTO clusters(owner_id, name) VALUES($1,'старое') "
                "ON CONFLICT DO NOTHING", _ALIEN)
            for bid in _BOTS:
                await pool.execute(
                    "INSERT INTO managed_bots(token, bot_id, added_by, is_active, "
                    "cluster) VALUES($1,$2,$3,TRUE,'старое')",
                    f"999:synthetic-{bid}", bid, _ME)
            app = web.Application()
            mod.setup_routes(app, pool)
            h = _handler(app)
            renamed = await _call(h, "старое", {"name": "новое"})
            bots_after = await pool.fetchval(
                "SELECT COUNT(*) FROM managed_bots WHERE added_by=$1 AND cluster='новое'",
                _ME)
            alien_kept = await pool.fetchval(
                "SELECT COUNT(*) FROM clusters WHERE owner_id=$1 AND name='старое'",
                _ALIEN)
            refused = await _call(h, "новое", {"name": "уже есть"})
            merged = await _call(h, "новое", {"name": "уже есть", "merge": True})
            left = await pool.fetchval(
                "SELECT COUNT(*) FROM clusters WHERE owner_id=$1 AND name='новое'", _ME)
            missing = await _call(h, "никогда не было", {"name": "что-нибудь"})
            same = await _call(h, "уже есть", {"name": "уже есть"})
            await _clean(pool)
            return (renamed, bots_after, alien_kept, refused, merged, left,
                    missing, same)
        finally:
            await pool.close()

    (renamed, bots_after, alien_kept, refused, merged, left, missing,
     same) = _run(go())
    assert renamed[0] == 200 and renamed[1]["moved"] == 2, renamed
    assert renamed[1]["merged"] is False and renamed[1]["bots"] == 2
    assert bots_after == 2, "боты обязаны переехать вместе с именем"
    assert alien_kept == 1, "чужой кластер с тем же именем остался на месте"
    assert refused[0] == 409 and "слило бы два" in refused[1]["error"], refused
    assert merged[0] == 200 and merged[1]["merged"] is True
    assert merged[1]["bots"] == 2 and left == 0, (
        "после слияния старого имени остаться не должно")
    assert missing[0] == 404, missing
    assert same[0] == 400 and "не изменилось" in same[1]["error"], same
