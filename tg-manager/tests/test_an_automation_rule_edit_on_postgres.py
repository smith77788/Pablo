"""Правка правила автоматизации через настоящий маршрут и Postgres.

ДАННЫЕ СИНТЕТИЧЕСКИЕ, токен бота — не настоящий. Замыслы 2, 8 и 10.
"""
from __future__ import annotations

import asyncio
import json
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(not DSN, reason="нужен живой Postgres")

_ME = 990_998_401
_ALIEN = 990_998_402
_BOT = 990_998_888
_MARKER = "/api/miniapp/bot/{bot_id}/automation/{rule_id}"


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


async def _call(handler, bot_id, rule_id, body):
    from aiohttp.test_utils import make_mocked_request
    req = make_mocked_request(
        "POST", f"/api/miniapp/bot/{bot_id}/automation/{rule_id}")
    req.match_info["bot_id"] = str(bot_id)
    req.match_info["rule_id"] = str(rule_id)

    async def _json():
        return body

    req.json = _json
    resp = await handler(req)
    return resp.status, json.loads(resp.body.decode())


def test_pravka_menyaet_svoe_i_ne_trogaet_chuzhoe(monkeypatch):
    import asyncpg
    from aiohttp import web

    import services.mini_app_api as api_mod
    from bot.utils import subscription as _sub
    from services import mini_app_bot_automation as mod

    uid_box = {"uid": _ME}
    monkeypatch.setattr(api_mod, "_get_uid", lambda _r: uid_box["uid"])

    async def _always_ok(*_a, **_kw):
        return True

    monkeypatch.setattr(_sub, "require_plan", _always_ok)

    async def go():
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        try:
            await pool.execute("DELETE FROM automation_rules WHERE bot_id=$1", _BOT)
            await pool.execute("DELETE FROM managed_bots WHERE bot_id=$1", _BOT)
            await pool.execute(
                "INSERT INTO managed_bots(token, bot_id, added_by, is_active) "
                "VALUES($1,$2,$3,TRUE)", "999:synthetic-not-a-real-token", _BOT, _ME)
            rid = await pool.fetchval(
                "INSERT INTO automation_rules(bot_id, name, trigger_type, "
                "trigger_value, action_type, action_value) "
                "VALUES($1,'Старое','keyword','скидка','send_message','Опечатка') "
                "RETURNING id", _BOT)
            app = web.Application()
            mod.setup_routes(app, pool)
            h = _handler(app)
            mine = await _call(h, _BOT, rid, {
                "trigger_type": "keyword", "trigger_value": "цена",
                "action_type": "send_message", "action_value": "Исправленный текст",
                "name": "Новое имя"})
            uid_box["uid"] = _ALIEN
            alien = await _call(h, _BOT, rid, {
                "trigger_type": "keyword", "trigger_value": "взлом",
                "action_type": "send_message", "action_value": "Чужое",
                "name": "Чужое"})
            uid_box["uid"] = _ME
            bad = await _call(h, _BOT, rid, {
                "trigger_type": "неведомое", "trigger_value": "x",
                "action_type": "send_message", "action_value": "y", "name": "z"})
            gone = await _call(h, _BOT, rid + 10_000, {
                "trigger_type": "keyword", "trigger_value": "цена",
                "action_type": "send_message", "action_value": "Текст", "name": "N"})
            row = dict(await pool.fetchrow(
                "SELECT name, trigger_value, action_value, is_active "
                "FROM automation_rules WHERE id=$1", rid))
            await pool.execute("DELETE FROM automation_rules WHERE bot_id=$1", _BOT)
            await pool.execute("DELETE FROM managed_bots WHERE bot_id=$1", _BOT)
            return mine, alien, bad, gone, row
        finally:
            await pool.close()

    mine, alien, bad, gone, row = _run(go())
    assert mine[0] == 200 and mine[1]["rule"]["name"] == "Новое имя", mine
    assert mine[1]["rule"]["action_value"] == "Исправленный текст"
    # Чужой владелец не меняет правило: бот не его.
    assert alien[0] == 404, alien
    assert bad[0] == 400 and "триггер" in bad[1]["error"].lower(), bad
    assert gone[0] == 404 and "возможно, оно удалено" in gone[1]["error"], gone
    # Правка не трогает включённость: это отдельное действие.
    assert row == {"name": "Новое имя", "trigger_value": "цена",
                   "action_value": "Исправленный текст", "is_active": True}, row
