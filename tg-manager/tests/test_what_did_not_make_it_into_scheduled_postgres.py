"""Непоставленные посты на НАСТОЯЩЕМ Postgres.

Проверяем на живой базе: отказ и зависший слот видны, отменённый владельцем и
свежезанятый слот — нет, чужие посты не видны, страница согласована с итогом.
ДАННЫЕ СИНТЕТИЧЕСКИЕ.

Замыслы 2, 7 и 8 docs/INTENT.md.
"""
from __future__ import annotations

import asyncio
import json
import os
from datetime import datetime, timedelta, timezone

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(not DSN, reason="нужен живой Postgres")

_ME = 990_998_041
_ALIEN = 990_998_042
_CH = -1_009_990_041
ROUTE = "/api/miniapp/channels/scheduled_problems"


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


async def _seed(pool):
    for uid in (_ME, _ALIEN):
        await pool.execute(
            "DELETE FROM channel_scheduled_posts WHERE owner_id=$1", uid)
    now = datetime.now(timezone.utc)
    rows = [
        # (owner, slot, status, error, text, updated_at)
        (_ME, now - timedelta(hours=3), "failed", "CHAT_WRITE_FORBIDDEN",
         "Отказ", now - timedelta(hours=3)),
        (_ME, now + timedelta(hours=5), "claimed", None, "Завис",
         now - timedelta(hours=2)),
        (_ME, now + timedelta(hours=6), "claimed", None, "Только что занят", now),
        (_ME, now + timedelta(hours=7), "cancelled", None, "Снят владельцем",
         now - timedelta(hours=1)),
        (_ME, now + timedelta(hours=8), "scheduled", None, "Стоит в Telegram",
         now - timedelta(hours=1)),
        (_ALIEN, now - timedelta(hours=2), "failed", "ЧУЖАЯ ОШИБКА", "Чужой",
         now - timedelta(hours=2)),
    ]
    for i, (uid, slot, st, err, text, upd) in enumerate(rows):
        await pool.execute(
            "INSERT INTO channel_scheduled_posts(owner_id, channel_id, acc_id, "
            "slot_at, status, error, text_head, created_at, updated_at) "
            "VALUES($1,$2,$3,$4,$5,$6,$7,$8,$8)",
            uid, _CH - i, 7000 + i, slot, st, err, text, upd)


async def _clean(pool):
    for uid in (_ME, _ALIEN):
        await pool.execute(
            "DELETE FROM channel_scheduled_posts WHERE owner_id=$1", uid)


def test_vidny_tolko_nastoyashchie_bedy_vladeltsa():
    import asyncpg
    from services import scheduled_fill as sf

    async def go():
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        try:
            await _seed(pool)
            data = await sf.list_problems(pool, _ME, days=7, limit=20)
            await _clean(pool)
            return data
        finally:
            await pool.close()

    d = _run(go())
    texts = {r["text"] for r in d["items"]}
    assert texts == {"Отказ", "Завис"}, d["items"]
    assert d["total"] == 2 and d["failed"] == 1 and d["stuck"] == 1
    bad = next(r for r in d["items"] if r["text"] == "Отказ")
    assert bad["words"] == "не поставился: CHAT_WRITE_FORBIDDEN"
    assert "ЧУЖАЯ ОШИБКА" not in json.dumps(d, ensure_ascii=False)


def test_ruchka_otvechaet_stranitsei_i_itogom(monkeypatch):
    import asyncpg
    from aiohttp import web
    from aiohttp.test_utils import make_mocked_request

    from services import mini_app_api, mini_app_channels
    monkeypatch.setattr(mini_app_api, "_get_uid", lambda r: _ME)

    async def go():
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        try:
            await _seed(pool)
            app = web.Application()
            mini_app_channels.setup_routes(app, pool)
            handler = next(r.handler for r in app.router.routes()
                           if getattr(r.resource, "canonical", "") == ROUTE)
            req = make_mocked_request("GET", ROUTE + "?days=7&limit=1")
            req._rel_url = req.rel_url.with_query({"days": "7", "limit": "1"})
            resp = await handler(req)
            page = json.loads(resp.body)
            req2 = make_mocked_request("GET", ROUTE)
            req2._rel_url = req2.rel_url.with_query({"days": "500"})
            resp2 = await handler(req2)
            await _clean(pool)
            return resp.status, page, resp2.status
        finally:
            await pool.close()

    status, page, bad_status = _run(go())
    assert status == 200 and page["ok"] is True
    assert len(page["items"]) == 1 and page["total"] == 2, page
    assert page["has_more"] is True, "страница обязана признаться, что она не вся"
    assert bad_status == 400, "окно в 500 дней обязано быть отклонено"


def test_pustoi_spisok_ne_vydaet_sebya_za_uspekh():
    import asyncpg
    from services import scheduled_fill as sf

    async def go():
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        try:
            await _clean(pool)
            return await sf.list_problems(pool, _ME, days=7)
        finally:
            await pool.close()

    d = _run(go())
    assert d["total"] == 0 and d["items"] == []
    assert "Уже вышедшие Telegram выпускает сам" in d["note"]
