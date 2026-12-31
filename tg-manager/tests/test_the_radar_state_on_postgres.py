"""Состояние радара на НАСТОЯЩЕМ Postgres.

ДАННЫЕ СИНТЕТИЧЕСКИЕ. Замыслы 6, 7 и 8 docs/INTENT.md.
"""
from __future__ import annotations

import asyncio
import json
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(not DSN, reason="нужен живой Postgres")

ROUTE = "/api/miniapp/admin/radar"
_KIND = "7d"


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


async def _seed(pool):
    await pool.execute("DELETE FROM telegram_radar_posts WHERE kind=$1", _KIND)
    rows = [("publish_failed", "CHAT_WRITE_FORBIDDEN", None, 1),
            ("publish_unknown", "", None, 2),
            ("published", "", 777, 3),
            ("pending_approval", "", None, 4)]
    for st, err, msg, ago in rows:
        await pool.execute(
            "INSERT INTO telegram_radar_posts(kind, trigger, period_start, "
            "period_end, status, mode, snapshot, body, error, "
            "published_message_id, created_at) VALUES($1,'schedule',"
            "now() - make_interval(days => $6 + 7), now() - make_interval(days => $6),"
            "$2,'approval_required','{}'::jsonb,'текст',$3,$4,"
            "now() - make_interval(days => $5))",
            _KIND, st, err or None, msg, ago, ago)


async def _clean(pool):
    await pool.execute("DELETE FROM telegram_radar_posts WHERE kind=$1", _KIND)


def test_sorvavshiesya_publikatsii_vidny_i_nazvany():
    import asyncpg
    from services import telegram_radar as radar

    async def go():
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        try:
            await _seed(pool)
            data = await radar.overview(pool, days=30, limit=10)
            await _clean(pool)
            return data
        finally:
            await pool.close()

    d = _run(go())
    assert d["needs_attention"] == 2, d["by_status"]
    assert d["pending"] == 1
    kinds = {i["status"]: i for i in d["items"]}
    assert kinds["publish_unknown"]["status_ru"] == (
        "ответа от Telegram не было — вслепую не повторяем")
    assert kinds["publish_failed"]["error"] == "CHAT_WRITE_FORBIDDEN"
    assert kinds["published"]["published"] is True
    # Адрес канала наружу не уходит даже админскому экрану.
    assert "target_chat" not in json.dumps(d, ensure_ascii=False)


def test_ruchka_zakryta_dlya_ne_admina(monkeypatch):
    import asyncpg
    from aiohttp import web
    from aiohttp.test_utils import make_mocked_request

    from services import mini_app_admin, mini_app_api
    stranger = 990_998_099
    monkeypatch.setattr(mini_app_api, "_get_uid", lambda r: stranger)

    async def go():
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        try:
            app = web.Application()
            mini_app_admin.setup_routes(app, pool)
            handler = next(r.handler for r in app.router.routes()
                           if getattr(r.resource, "canonical", "") == ROUTE)
            resp = await handler(make_mocked_request("GET", ROUTE))
            return resp.status, resp.body
        finally:
            await pool.close()

    status, body = _run(go())
    assert status == 403, "состояние платформы — не для чужого"
    assert "Раздел только для владельца платформы" in body.decode()
