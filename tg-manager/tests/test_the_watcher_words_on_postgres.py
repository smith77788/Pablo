"""Правка слов перехвата через настоящий маршрут и живой Postgres.

ДАННЫЕ СИНТЕТИЧЕСКИЕ. Замыслы 2, 8 и 10.
"""
from __future__ import annotations

import asyncio
import json
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(not DSN, reason="нужен живой Postgres")

_ME = 990_998_701
_ALIEN = 990_998_702
_MARKER = "/api/miniapp/keyword_watcher/{watcher_id}/keywords"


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


async def _call(handler, wid, body):
    from aiohttp.test_utils import make_mocked_request
    req = make_mocked_request("POST", f"/api/miniapp/keyword_watcher/{wid}/keywords")
    req.match_info["watcher_id"] = str(wid)

    async def _json():
        return body

    req.json = _json
    resp = await handler(req)
    return resp.status, json.loads(resp.body.decode())


def test_slova_menyayutsya_a_pojmannoe_ostayotsya(monkeypatch):
    import asyncpg
    from aiohttp import web

    import services.mini_app_api as api_mod
    from services import mini_app_keywords as mod

    uid_box = {"uid": _ME}
    monkeypatch.setattr(api_mod, "_get_uid", lambda _r: uid_box["uid"])

    async def go():
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        try:
            await pool.execute(
                "DELETE FROM keyword_watchers WHERE owner_id=ANY($1::bigint[])",
                [_ME, _ALIEN])
            wid = await pool.fetchval(
                "INSERT INTO keyword_watchers(owner_id, account_id, chat_ref, "
                "chat_title, keywords, hits_count) "
                "VALUES($1, 777, '@sintetika', 'Синтетика', "
                "'[\"ищу подрядчика\"]'::jsonb, 5) RETURNING id", _ME)
            app = web.Application()
            mod.setup_routes(app, pool)
            h = _handler(app)
            ok = await _call(h, wid, {"keywords": "Нужен Бот, нужен бот,  ищу подрядчика"})
            empty = await _call(h, wid, {"keywords": "  ,  "})
            uid_box["uid"] = _ALIEN
            alien = await _call(h, wid, {"keywords": "чужое слово"})
            uid_box["uid"] = _ME
            gone = await _call(h, wid + 10_000, {"keywords": "слово"})
            row = dict(await pool.fetchrow(
                "SELECT keywords, hits_count, chat_ref, account_id, status "
                "FROM keyword_watchers WHERE id=$1", wid))
            await pool.execute(
                "DELETE FROM keyword_watchers WHERE owner_id=ANY($1::bigint[])",
                [_ME, _ALIEN])
            return ok, empty, alien, gone, row
        finally:
            await pool.close()

    ok, empty, alien, gone, row = _run(go())
    assert ok[0] == 200 and ok[1]["keywords"] == ["нужен бот", "ищу подрядчика"], ok
    assert empty[0] == 400 and "ключевого слова" in empty[1]["error"], empty
    assert alien[0] == 404, alien
    assert gone[0] == 404 and "возможно, он удалён" in gone[1]["error"], gone
    words = row["keywords"] if isinstance(row["keywords"], list) else json.loads(row["keywords"])
    assert words == ["нужен бот", "ищу подрядчика"], row
    # Пойманное, чат, аккаунт и состояние остались как были.
    assert row["hits_count"] == 5 and row["chat_ref"] == "@sintetika"
    assert row["account_id"] == 777 and row["status"] == "active"
