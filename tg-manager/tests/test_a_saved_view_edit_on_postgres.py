"""Правка сохранённого вида через настоящий маршрут и живой Postgres.

ДАННЫЕ СИНТЕТИЧЕСКИЕ. Замыслы 3, 8 и 10.
"""
from __future__ import annotations

import asyncio
import json
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(not DSN, reason="нужен живой Postgres")

_ME = 990_998_601
_ALIEN = 990_998_602
_MARKER = "/api/miniapp/views/{view_id}/update"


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


async def _call(handler, vid, body):
    from aiohttp.test_utils import make_mocked_request
    req = make_mocked_request("POST", f"/api/miniapp/views/{vid}/update")
    req.match_info["view_id"] = str(vid)

    async def _json():
        return body

    req.json = _json
    resp = await handler(req)
    return resp.status, json.loads(resp.body.decode())


def test_pravka_vida_menyaet_svoe_i_ne_trogaet_chuzhoe(monkeypatch):
    import asyncpg
    from aiohttp import web

    import services.mini_app_api as api_mod
    from services import mini_app_saved_views as mod

    uid_box = {"uid": _ME}
    monkeypatch.setattr(api_mod, "_get_uid", lambda _r: uid_box["uid"])

    async def go():
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        try:
            await pool.execute("DELETE FROM saved_views WHERE owner_id=ANY($1::bigint[])",
                               [_ME, _ALIEN])
            mine = await pool.fetchval(
                "INSERT INTO saved_views(owner_id, kind, name, params) "
                "VALUES($1,'accounts','Мёртвые RU','{\"filter\":\"dead\"}'::jsonb) "
                "RETURNING id", _ME)
            other = await pool.fetchval(
                "INSERT INTO saved_views(owner_id, kind, name, params) "
                "VALUES($1,'accounts','Занятое имя','{}'::jsonb) RETURNING id", _ME)
            app = web.Application()
            mod.setup_routes(app, pool)
            h = _handler(app)
            renamed = await _call(h, mine, {"name": "Мёртвые Украина"})
            rewritten = await _call(h, mine, {"params": {"filter": "alive", "q": "киев"}})
            busy = await _call(h, mine, {"name": "Занятое имя"})
            empty = await _call(h, mine, {})
            uid_box["uid"] = _ALIEN
            alien = await _call(h, mine, {"name": "Чужое"})
            uid_box["uid"] = _ME
            gone = await _call(h, mine + 10_000, {"name": "Нет такого"})
            row = dict(await pool.fetchrow(
                "SELECT name, params FROM saved_views WHERE id=$1", mine))
            kept = dict(await pool.fetchrow(
                "SELECT name FROM saved_views WHERE id=$1", other))
            await pool.execute("DELETE FROM saved_views WHERE owner_id=ANY($1::bigint[])",
                               [_ME, _ALIEN])
            return renamed, rewritten, busy, empty, alien, gone, row, kept
        finally:
            await pool.close()

    renamed, rewritten, busy, empty, alien, gone, row, kept = _run(go())
    assert renamed[0] == 200 and renamed[1]["name"] == "Мёртвые Украина", renamed
    # Переименование не трогает срез.
    assert renamed[1]["params"] == {"filter": "dead"}, renamed
    assert rewritten[0] == 200 and rewritten[1]["params"] == {"filter": "alive", "q": "киев"}
    assert rewritten[1]["name"] == "Мёртвые Украина"
    assert busy[0] == 409 and "уже есть" in busy[1]["error"], busy
    assert empty[0] == 400 and "Нечего менять" in empty[1]["error"], empty
    assert alien[0] == 404, alien
    assert gone[0] == 404 and "возможно, он удалён" in gone[1]["error"], gone
    params = row["params"] if isinstance(row["params"], dict) else json.loads(row["params"])
    assert row["name"] == "Мёртвые Украина" and params == {"filter": "alive", "q": "киев"}
    assert kept["name"] == "Занятое имя"
