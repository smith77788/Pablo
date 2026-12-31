"""Правка шаблона ответа через настоящий маршрут и живой Postgres.

ДАННЫЕ СИНТЕТИЧЕСКИЕ. Замыслы 2, 8 и 10.
"""
from __future__ import annotations

import asyncio
import json
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(not DSN, reason="нужен живой Postgres")

_ME = 990_998_801
_ALIEN = 990_998_802
_MARKER = "/api/miniapp/leads/templates/{tpl_id}"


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


async def _call(handler, tid, body):
    from aiohttp.test_utils import make_mocked_request
    req = make_mocked_request("POST", f"/api/miniapp/leads/templates/{tid}")
    req.match_info["tpl_id"] = str(tid)

    async def _json():
        return body

    req.json = _json
    resp = await handler(req)
    return resp.status, json.loads(resp.body.decode())


def test_pravka_shablona_menyaet_svoe_i_ne_trogaet_chuzhoe(monkeypatch):
    import asyncpg
    from aiohttp import web

    import services.mini_app_api as api_mod
    from services import lead_desk as ld
    from services import mini_app_leads as mod

    uid_box = {"uid": _ME}
    monkeypatch.setattr(api_mod, "_get_uid", lambda _r: uid_box["uid"])

    async def go():
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        try:
            await pool.execute(
                "DELETE FROM lead_templates WHERE owner_id=ANY($1::bigint[])",
                [_ME, _ALIEN])
            auto_body = "Здравствуйте! Пришлю прайс"
            auto = await pool.fetchval(
                "INSERT INTO lead_templates(owner_id, title, body) "
                "VALUES($1,$2,$3) RETURNING id",
                _ME, ld.template_title(auto_body), auto_body)
            named = await pool.fetchval(
                "INSERT INTO lead_templates(owner_id, title, body) "
                "VALUES($1,'Своя подпись','Старый текст') RETURNING id", _ME)
            app = web.Application()
            mod.setup_routes(app, pool)
            h = _handler(app)
            fixed = await _call(h, auto, {"body": "Здравствуйте! Пришлю цены сегодня"})
            kept = await _call(h, named, {"body": "Новый текст", "title": "Своя подпись"})
            empty = await _call(h, auto, {"body": "   "})
            huge = await _call(h, auto, {"body": "я" * 4001})
            uid_box["uid"] = _ALIEN
            alien = await _call(h, auto, {"body": "Чужой текст"})
            uid_box["uid"] = _ME
            gone = await _call(h, auto + 10_000, {"body": "Нет такого"})
            rows = {int(r["id"]): dict(r) for r in await pool.fetch(
                "SELECT id, title, body FROM lead_templates WHERE owner_id=$1", _ME)}
            await pool.execute(
                "DELETE FROM lead_templates WHERE owner_id=ANY($1::bigint[])",
                [_ME, _ALIEN])
            return fixed, kept, empty, huge, alien, gone, rows, auto, named
        finally:
            await pool.close()

    fixed, kept, empty, huge, alien, gone, rows, auto, named = _run(go())
    assert fixed[0] == 200, fixed
    # Взятая из текста подпись пересобрана по НОВОМУ тексту.
    assert fixed[1]["title"] == "Здравствуйте! Пришлю цены сегод…", fixed
    assert rows[auto]["body"] == "Здравствуйте! Пришлю цены сегодня"
    # Своя подпись сохранена.
    assert kept[0] == 200 and kept[1]["title"] == "Своя подпись", kept
    assert rows[named]["body"] == "Новый текст"
    assert empty[0] == 400 and "Пустой текст" in empty[1]["error"], empty
    assert huge[0] == 400 and "4000" in huge[1]["error"], huge
    assert alien[0] == 404, alien
    assert gone[0] == 404 and "возможно, он удалён" in gone[1]["error"], gone
