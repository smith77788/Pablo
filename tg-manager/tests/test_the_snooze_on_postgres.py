"""Откладывание разговора — через настоящие маршруты и живой Postgres.

ДАННЫЕ СИНТЕТИЧЕСКИЕ. Замыслы 2, 6, 8.
"""
from __future__ import annotations

import asyncio
import json
import os
from datetime import datetime, timedelta, timezone

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(not DSN, reason="нужен живой Postgres")

_OWNER = 990_998_931
_PEER = 990_998_932


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def _handler(app, path, method="POST"):
    for r in app.router.routes():
        if r.resource.canonical == path and r.method == method:
            return r.handler
    raise AssertionError(path + " не зарегистрирован")


async def _call(handler, pid, body=None):
    from aiohttp.test_utils import make_mocked_request
    req = make_mocked_request("POST", f"/api/miniapp/inbox/{pid}/x")
    req.match_info["peer_user_id"] = str(pid)

    async def _json():
        return body or {}

    req.json = _json
    resp = await handler(req)
    return resp.status, json.loads(resp.body.decode())


def test_otlozhit_vernut_i_srok(monkeypatch):
    import asyncpg
    from aiohttp import web

    import services.mini_app_api as api_mod
    import services.mini_app_crm as crm_mod

    monkeypatch.setattr(api_mod, "_get_uid", lambda _r: _OWNER)
    monkeypatch.setattr(crm_mod, "_get_uid", lambda _r: _OWNER, raising=False)

    async def go():
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        try:
            await pool.execute("DELETE FROM inbox_snoozes WHERE owner_id=$1", _OWNER)
            app = web.Application()
            crm_mod.setup_routes(app, pool)
            snooze = _handler(app, "/api/miniapp/inbox/{peer_user_id}/snooze")
            wake = _handler(app, "/api/miniapp/inbox/{peer_user_id}/wake")
            bad = await _call(snooze, _PEER, {"period": "вчера"})
            ok = await _call(snooze, _PEER, {"period": "1d"})
            row1 = await pool.fetchrow(
                "SELECT until_at FROM inbox_snoozes WHERE owner_id=$1 AND peer_user_id=$2",
                _OWNER, _PEER)
            # Повтор сдвигает срок, а не заводит вторую строку.
            again = await _call(snooze, _PEER, {"period": "7d"})
            n = await pool.fetchval(
                "SELECT COUNT(*) FROM inbox_snoozes WHERE owner_id=$1", _OWNER)
            woke = await _call(wake, _PEER)
            twice = await _call(wake, _PEER)
            left = await pool.fetchval(
                "SELECT COUNT(*) FROM inbox_snoozes WHERE owner_id=$1", _OWNER)
            return bad, ok, row1, again, int(n), woke, twice, int(left)
        finally:
            await pool.close()

    bad, ok, row1, again, n, woke, twice, left = _run(go())
    assert bad[0] == 400 and "Выберите" in bad[1]["error"], bad
    assert ok[0] == 200 and "вернётся завтра" == ok[1]["words"], ok
    now = datetime.now(timezone.utc)
    assert timedelta(hours=23) < row1["until_at"] - now < timedelta(hours=25)
    assert again[0] == 200 and n == 1, (again, n)
    assert woke[0] == 200 and twice[0] == 404, (woke, twice)
    assert "не был отложен" in twice[1]["error"]
    assert left == 0
