"""Предпросмотр массового удаления на НАСТОЯЩЕМ Postgres, через маршрут.

Ничего не удаляется: тест проверяет, что предпросмотр только читает.
ДАННЫЕ СИНТЕТИЧЕСКИЕ. Замыслы 2, 7 и 8 docs/INTENT.md.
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
_MARKER = "/api/miniapp/accounts/mass/preview"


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


async def _call(handler, ids):
    from aiohttp.test_utils import make_mocked_request
    req = make_mocked_request("POST", _MARKER)

    async def _json():
        return {"account_ids": ids}

    req.json = _json
    resp = await handler(req)
    return resp.status, json.loads(resp.body.decode())


def test_schitaet_zhivykh_i_svezhest_proverki(monkeypatch):
    import asyncpg
    from aiohttp import web

    import services.mini_app_api as api_mod
    from services import mini_app_accounts as mod

    monkeypatch.setattr(api_mod, "_get_uid", lambda _r: _ME)

    async def go():
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        try:
            await pool.execute(
                "DELETE FROM tg_accounts WHERE owner_id = ANY($1::bigint[])",
                [_ME, _ALIEN])
            ids = {}
            rows = (
                ("живой", _ME, "active", "40 days"),
                ("мёртвый", _ME, "banned", "2 days"),
                ("без проверки", _ME, "session_expired", None),
                ("чужой", _ALIEN, "active", "1 day"),
            )
            for tag, owner, status, checked in rows:
                ids[tag] = await pool.fetchval(
                    "INSERT INTO tg_accounts(owner_id, phone, session_str, acc_status, "
                    "status_checked_at) VALUES($1,$2,'synthetic',$3, "
                    "CASE WHEN $4::text IS NULL THEN NULL "
                    "     ELSE now() - $4::interval END) RETURNING id",
                    owner, f"+99901{abs(hash(tag)) % 10**6}", status, checked)
            app = web.Application()
            mod.setup_routes(app, pool)
            h = _handler(app)
            mine = await _call(h, [ids["живой"], ids["мёртвый"],
                                   ids["без проверки"], ids["чужой"]])
            alien_only = await _call(h, [ids["чужой"]])
            empty = await _call(h, [])
            left = await pool.fetchval(
                "SELECT COUNT(*) FROM tg_accounts WHERE owner_id = ANY($1::bigint[])",
                [_ME, _ALIEN])
            await pool.execute(
                "DELETE FROM tg_accounts WHERE owner_id = ANY($1::bigint[])",
                [_ME, _ALIEN])
            return mine, alien_only, empty, left
        finally:
            await pool.close()

    mine, alien_only, empty, left = _run(go())
    assert mine[0] == 200, mine
    # Чужой аккаунт не найден: отмечено четыре, своих три.
    assert mine[1]["asked"] == 4 and mine[1]["found"] == 3, mine[1]
    assert mine[1]["alive"] == 1, "живой по статусу ровно один"
    assert mine[1]["never_checked"] == 1
    assert "живых по статусу: 1" in mine[1]["words"]
    assert "никогда не проверялись: 1" in mine[1]["words"]
    assert alien_only[0] == 404 and "уже нет" in alien_only[1]["error"]
    assert empty[0] == 400
    assert left == 4, "предпросмотр ничего не удаляет"
