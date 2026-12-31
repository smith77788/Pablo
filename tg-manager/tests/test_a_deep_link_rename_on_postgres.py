"""Переименование ссылки бота через настоящий маршрут и живой Postgres.

ДАННЫЕ СИНТЕТИЧЕСКИЕ, токен бота — не настоящий. Замыслы 2, 8 и 10.
"""
from __future__ import annotations

import asyncio
import json
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(not DSN, reason="нужен живой Postgres")

_ME = 990_998_901
_ALIEN = 990_998_902
_BOT = 990_998_777
_MARKER = "/api/miniapp/deeplink/{link_id}"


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


async def _call(handler, link_id, body):
    from aiohttp.test_utils import make_mocked_request
    req = make_mocked_request("POST", f"/api/miniapp/deeplink/{link_id}")
    req.match_info["link_id"] = str(link_id)

    async def _json():
        return body

    req.json = _json
    resp = await handler(req)
    return resp.status, json.loads(resp.body.decode())


def test_pereimenovanie_ne_tronulo_ssylku_i_kliki(monkeypatch):
    import asyncpg
    from aiohttp import web

    import services.mini_app_api as api_mod

    uid_box = {"uid": _ME}
    monkeypatch.setattr(api_mod, "_get_uid", lambda _r: uid_box["uid"])

    async def _always_ok(*_a, **_kw):
        return True

    from bot.utils import subscription as _sub
    monkeypatch.setattr(_sub, "require_plan", _always_ok)

    async def go():
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        try:
            await pool.execute("DELETE FROM bot_deep_links WHERE bot_id=$1", _BOT)
            await pool.execute("DELETE FROM managed_bots WHERE bot_id=$1", _BOT)
            await pool.execute(
                "INSERT INTO managed_bots(token, bot_id, added_by, is_active) "
                "VALUES($1,$2,$3,TRUE)", "999:synthetic-not-a-real-token", _BOT, _ME)
            lid = await pool.fetchval(
                "INSERT INTO bot_deep_links(bot_id, name, start_param, click_count, "
                "unique_users) VALUES($1,'Опечтка','promo_spring',42,7) RETURNING id",
                _BOT)
            app = web.Application()
            api_mod.setup_routes(app, pool)
            h = _handler(app)
            ok = await _call(h, lid, {"name": "Весенняя акция"})
            empty = await _call(h, lid, {"name": "   "})
            uid_box["uid"] = _ALIEN
            alien = await _call(h, lid, {"name": "Чужое имя"})
            uid_box["uid"] = _ME
            gone = await _call(h, lid + 10_000, {"name": "Нет такой"})
            row = dict(await pool.fetchrow(
                "SELECT name, start_param, click_count, unique_users "
                "FROM bot_deep_links WHERE id=$1", lid))
            await pool.execute("DELETE FROM bot_deep_links WHERE bot_id=$1", _BOT)
            await pool.execute("DELETE FROM managed_bots WHERE bot_id=$1", _BOT)
            return ok, empty, alien, gone, row
        finally:
            await pool.close()

    ok, empty, alien, gone, row = _run(go())
    assert ok[0] == 200 and ok[1]["name"] == "Весенняя акция", ok
    assert ok[1]["start_param"] == "promo_spring" and ok[1]["click_count"] == 42
    assert empty[0] == 400 and "Назовите ссылку" in empty[1]["error"], empty
    assert alien[0] == 404, alien
    assert gone[0] == 404 and "возможно, она удалена" in gone[1]["error"], gone
    # Сама ссылка и её счётчики остались как были: у людей она не сломалась.
    assert row == {"name": "Весенняя акция", "start_param": "promo_spring",
                   "click_count": 42, "unique_users": 7}, row
