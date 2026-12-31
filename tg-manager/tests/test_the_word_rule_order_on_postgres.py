"""Перестановка правила словами через настоящий маршрут и Postgres.

ДАННЫЕ СИНТЕТИЧЕСКИЕ. Замыслы 3, 8 и 9.
"""
from __future__ import annotations

import asyncio
import json
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(not DSN, reason="нужен живой Postgres")

_ME = 990_998_501
_MARKER = "/api/miniapp/word_rules/{index}/move"


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def _handler(app, marker=_MARKER, method="POST"):
    for r in app.router.routes():
        if r.resource.canonical == marker and r.method == method:
            return r.handler
    raise AssertionError(marker + " не зарегистрирован")


async def _get_state(handler):
    from aiohttp.test_utils import make_mocked_request
    resp = await handler(make_mocked_request("GET", "/api/miniapp/word_rules"))
    return json.loads(resp.body.decode())


async def _call(handler, index, body):
    from aiohttp.test_utils import make_mocked_request
    req = make_mocked_request("POST", f"/api/miniapp/word_rules/{index}/move")
    req.match_info["index"] = str(index)

    async def _json():
        return body

    req.json = _json
    resp = await handler(req)
    return resp.status, json.loads(resp.body.decode())


def test_perestanovka_menyaet_prioritet_i_zovet_perekrytoe(monkeypatch):
    import asyncpg
    from aiohttp import web

    import services.mini_app_api as api_mod
    from services import mini_app_word_rules as mod
    from services import word_rules as wr

    monkeypatch.setattr(api_mod, "_get_uid", lambda _r: _ME)

    async def go():
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        try:
            # Широкое правило стоит первым и забирает заказы у узкого.
            await wr.save(pool, _ME, [
                {"user_id": _ME, "city": "киев", "min_cents": None, "big": False},
                {"user_id": _ME + 1, "city": "киев", "min_cents": 500000,
                 "big": False},
            ])
            app = web.Application()
            mod.setup_routes(app, pool)
            h = _handler(app)
            before = await _get_state(_handler(app, "/api/miniapp/word_rules", "GET"))
            up = await _call(h, 1, {"dir": "up"})
            after = await wr.load(pool, _ME)
            edge = await _call(h, 0, {"dir": "up"})
            gone = await _call(h, 9, {"dir": "down"})
            await wr.save(pool, _ME, [])
            return before, up, after, edge, gone
        finally:
            await pool.close()

    before, up, after, edge, gone = _run(go())
    # До перестановки узкое правило перекрыто широким и не сработает ни разу.
    assert before["rules"][0]["shadowed_by"] is None, before
    assert before["rules"][1]["shadowed_by"] == 0, before
    assert "№1" in before["rules"][1]["shadow_words"]
    assert "приоритет" in before["order_note"]
    assert up[0] == 200 and up[1]["index"] == 0, up
    # Порядок в хранилище действительно изменился.
    assert [r["user_id"] for r in after] == [_ME + 1, _ME], after
    # После перестановки перекрытия НЕТ: узкое правило стоит выше широкого и
    # снова работает — ради этого перестановка и нужна.
    rules = up[1]["rules"]
    assert [r["shadowed_by"] for r in rules] == [None, None], rules
    assert rules[0]["can_up"] is False and rules[0]["can_down"] is True
    assert rules[1]["can_down"] is False
    # Край списка — не поломка, а «уже первое»; номера нет — 404.
    assert edge[0] == 409 and "уже первое" in edge[1]["error"], edge
    assert gone[0] == 404, gone
