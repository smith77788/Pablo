"""Чипы срезов на экране ботов считают весь парк, а не страницу.

РАЗРЫВ. «⚠️ Проблема 3 · 🟢 Работают 12 · ⏸ Выключены 1» считалось по массиву
`BOTS`, то есть по ЗАГРУЖЕННОЙ странице (шаг — 500 ботов). У владельца с
парком больше страницы число на чипе было неправдой. Хуже: чип, за которым
среди загруженных никого нет, на экране не показывается вовсе, — значит, бот
с отозванным токеном, оказавшийся за границей страницы, был сразу и
непосчитан, и недостижим: срезом до него не добраться, потому что среза нет.

А «токен отозван» — это молчащий бот, которому пишут подписчики. Ровно то,
ради чего заведён services/bot_health.py.

ЧТО ТЕПЕРЬ. `/api/miniapp/bots` отдаёт `counts` по всему парку: лёгкий запрос
без присоединения подписчиков и тот же `bot_health.describe`, что отдаёт
состояние строкам списка. Второго источника правды о здоровье бота не
появилось — это проверяется ниже прямым сравнением с `describe`.

Под серверным поиском экран считает найденное: агрегат по парку рассказывал
бы не про то, что на экране.
"""
from __future__ import annotations

import asyncio
import json
from urllib.parse import urlencode

import pytest
from aiohttp import web

from services import bot_health as _bh
from services import mini_app_api as M
from tests.miniapp_source import js_function

UID = 880088

# Парк: рабочий, выключенный владельцем, с отозванным токеном (нужен человек)
# и заблокированный Telegram. Два последних — «проблема».
PARK = [
    {"bot_id": 1, "is_active": True, "last_error": None, "fail_streak": 0,
     "tg_blocked_at": None, "tg_block_reason": None},
    {"bot_id": 2, "is_active": False, "last_error": None, "fail_streak": 0,
     "tg_blocked_at": None, "tg_block_reason": None},
    {"bot_id": 3, "is_active": False, "last_error": "unauthorized",
     "fail_streak": 9, "tg_blocked_at": None, "tg_block_reason": None},
    {"bot_id": 4, "is_active": True, "last_error": None, "fail_streak": 0,
     "tg_blocked_at": "2026-12-01", "tg_block_reason": "правила"},
]


class _Pool:
    """Парк из четырёх ботов; страница списка отдаёт ровно одного."""

    async def fetch(self, q, *a):
        if "managed_bots" not in q:
            return []
        if "subs" in q or "subscriber_count" in q:
            # Страница списка — один бот: ровно та ситуация, когда счёт по
            # загруженному разошёлся бы с парком.
            return [{**PARK[0], "username": "a", "first_name": "A",
                     "is_owned": True, "subscriber_count": 0, "total_users": 0,
                     "last_ok_at": None, "extra_username": None}]
        return [dict(r) for r in PARK]

    async def fetchrow(self, q, *a):
        return None

    async def fetchval(self, q, *a):
        return len(PARK)

    async def execute(self, q, *a):
        return "OK"


class _Req:
    def __init__(self, **query):
        self.rel_url = type("U", (), {"query": dict(query)})()
        self.headers: dict[str, str] = {}
        self.query = dict(query)
        self.query_string = urlencode(query)


@pytest.fixture(autouse=True)
def _auth(monkeypatch):
    monkeypatch.setattr(M, "_get_uid", lambda r: UID)
    M._cache.clear()
    yield
    M._cache.clear()


def _call(**query) -> dict:
    app = web.Application()
    M.setup_routes(app, _Pool())
    for route in app.router.routes():
        info = route.resource.get_info() if route.resource else {}
        path = info.get("path") or info.get("formatter") or ""
        if route.method == "GET" and path == "/api/miniapp/bots":
            resp = asyncio.run(route.handler(_Req(**query)))
            return json.loads(resp.body.decode("utf-8"))
    raise AssertionError("роут /api/miniapp/bots не зарегистрирован")


def test_the_counts_come_from_the_whole_fleet():
    d = _call(limit="500", offset="0")
    assert len(d["bots"]) == 1, "подготовка сломалась: страница должна быть короче парка"
    c = d.get("counts")
    assert c, "ручка не отдаёт срезы по парку — чипы снова посчитают страницу"
    assert c["total"] == len(PARK), f"срезы считают страницу, а не парк: {c}"


def test_a_revoked_token_is_counted_even_outside_the_page():
    c = _call(limit="500", offset="0")["counts"]
    assert c["problem"] >= 2, (
        f"бот с отозванным токеном и заблокированный Telegram не попали в "
        f"«Проблему»: {c} — чип за границей страницы не показался бы вовсе")
    assert c["attention"] >= 2, f"счёт «нужен человек» разошёлся: {c}"


def test_the_counts_agree_with_the_one_source_of_truth():
    """Срезы считает тот же describe, что подписывает строку списка."""
    c = _call(limit="500", offset="0")["counts"]
    mine = {"ok": 0, "off": 0, "problem": 0}
    for r in PARK:
        st = _bh.describe(dict(r)).get("state")
        mine["ok" if st == "ok" else "off" if st == "off" else "problem"] += 1
    assert {k: c[k] for k in mine} == mine, (
        f"срезы разошлись с bot_health.describe: {c} против {mine} — "
        "у состояния бота появился второй источник правды")


def test_the_screen_prefers_the_fleet_numbers():
    src = js_function("renderBotFilterChips")
    assert "BOT_COUNTS" in src, "чипы снова считают загруженную страницу"
    assert "searching" in src, (
        "под серверным поиском чипы обязаны считать найденное, а не парк")
    for name in ("loadBots", "loadMoreBots"):
        assert "BOT_COUNTS" in js_function(name), (
            f"{name} не запоминает срезы по парку — чипы останутся без чисел")
