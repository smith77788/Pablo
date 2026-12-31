"""Прогноз массового вступления на НАСТОЯЩЕМ Postgres, через маршрут.

Ничего не ставится в очередь и в Telegram не уходит. ДАННЫЕ СИНТЕТИЧЕСКИЕ.
Замыслы 2, 7 и 8 docs/INTENT.md.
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
_MARKER = "/api/miniapp/channels/bulk_membership/preview"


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


async def _call(handler, body):
    from aiohttp.test_utils import make_mocked_request
    req = make_mocked_request("POST", _MARKER)

    async def _json():
        return body

    req.json = _json
    resp = await handler(req)
    return resp.status, json.loads(resp.body.decode())


def test_prognoz_schitaet_svoi_zhivye_akkaunty(monkeypatch):
    import asyncpg
    from aiohttp import web

    import services.mini_app_api as api_mod
    from services import mini_app_channels as mod

    monkeypatch.setattr(api_mod, "_get_uid", lambda _r: _ME)

    async def go():
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        try:
            await pool.execute(
                "DELETE FROM tg_accounts WHERE owner_id = ANY($1::bigint[])",
                [_ME, _ALIEN])
            ids = {}
            for tag, owner, active, session in (
                    ("живой1", _ME, True, "synthetic"),
                    ("живой2", _ME, True, "synthetic"),
                    ("выключен", _ME, False, "synthetic"),
                    ("чужой", _ALIEN, True, "synthetic")):
                ids[tag] = await pool.fetchval(
                    "INSERT INTO tg_accounts(owner_id, phone, is_active, session_str, "
                    "trust_score) VALUES($1,$2,$3,$4,80) RETURNING id",
                    owner, f"+99900{abs(hash(tag)) % 10**7}", active, session)
            app = web.Application()
            mod.setup_routes(app, pool)
            h = _handler(app)
            asked = [ids["живой1"], ids["живой2"], ids["выключен"],
                     ids["чужой"]]
            ok = await _call(h, {"kind": "join", "targets": ["@a", "@b", "@c"],
                                 "account_ids": asked})
            none_ok = await _call(h, {"kind": "join", "targets": ["@a"],
                                      "account_ids": [ids["чужой"]]})
            no_targets = await _call(h, {"kind": "join", "targets": [],
                                         "account_ids": asked})
            queued = await pool.fetchval(
                "SELECT COUNT(*) FROM operation_queue WHERE owner_id=$1", _ME)
            await pool.execute(
                "DELETE FROM tg_accounts WHERE owner_id = ANY($1::bigint[])",
                [_ME, _ALIEN])
            return ok, none_ok, no_targets, queued
        finally:
            await pool.close()

    ok, none_ok, no_targets, queued = _run(go())
    assert ok[0] == 200, ok
    # Два живых своих аккаунта из четырёх запрошенных: выключенный и чужой в
    # работу не пойдут — и в прогноз тоже.
    assert ok[1]["accounts"] == 2 and ok[1]["skipped_accounts"] == 2, ok[1]
    assert ok[1]["total_items"] == 6, ok[1]
    assert ok[1]["risk_level"] in ("low", "medium", "high")
    assert "займёт" in ok[1]["words"] and "риск" in ok[1]["words"]
    assert none_ok[0] == 400 and "активных аккаунтов" in none_ok[1]["error"]
    assert no_targets[0] == 400
    assert queued == 0, "предпросмотр не ставит операции"
