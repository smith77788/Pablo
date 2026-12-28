"""Мастера ботов говорят причину, а не «Повторите позже» (A6, пачка 5).

Маршруты ботов (автоответы, ссылки, команды, аватар, профиль, воронки,
расписания, массовые изменения) ловили любое исключение одной веткой и
отвечали общей фразой или фразой мастера без причины. Теперь понятный сбой —
такая запись уже есть, текст длиннее поля, связанная запись удалена, база не
ответила — приходит русской причиной с кодом через services/owner_reason.
Неизвестное остаётся фразой мастера («Не удалось создать автоответ»), а где
её нет — общей: причину не выдумываем.
"""
from __future__ import annotations

import asyncio
import inspect
import json

import asyncpg
from aiohttp import web

from services import mini_app_api as M
from services import mini_app_bots
from services import owner_reason as R

UID = 770012


class _Pool:
    def __init__(self, exc):
        self._exc = exc

    async def fetchval(self, q, *a):
        return 1

    async def fetchrow(self, q, *a):
        if "INSERT INTO auto_replies" in q:
            raise self._exc
        return {"id": 1}

    async def fetch(self, q, *a):
        return []

    async def execute(self, q, *a):
        return "OK"


class _Req:
    def __init__(self, match, body):
        self.match_info = match
        self._body = body
        self.headers = {}
        self.rel_url = type("U", (), {"query": {}})()
        self.query = {}
        self.query_string = ""

    async def json(self):
        return self._body


def _create_auto_reply(monkeypatch, exc):
    monkeypatch.setattr(M, "_get_uid", lambda r: UID)
    app = web.Application()
    M.setup_routes(app, _Pool(exc))
    for r in app.router.routes():
        info = r.resource.get_info() if r.resource else {}
        if r.method == "POST" and info.get("formatter") == "/api/miniapp/bot/{bot_id}/auto_reply":
            req = _Req({"bot_id": "42"}, {"trigger_type": "any", "response_text": "Привет"})
            resp = asyncio.run(r.handler(req))
            return resp.status, json.loads(resp.body.decode("utf-8"))
    raise AssertionError("route")


def test_a_known_failure_comes_back_with_its_reason(monkeypatch):
    st, d = _create_auto_reply(monkeypatch, asyncpg.StringDataRightTruncationError("long"))
    assert st == 400 and d["code"] == "too_long" and "сократите" in d["error"]


def test_the_database_not_answering_is_said_plainly(monkeypatch):
    st, d = _create_auto_reply(monkeypatch, asyncpg.TooManyConnectionsError("many"))
    assert st == 503 and d["code"] == "db_unavailable"


def test_a_timeout_does_not_blame_the_database(monkeypatch):
    # Таймаут бывает и у Telegram, и у прокси: «база не ответила» неправда.
    st, d = _create_auto_reply(monkeypatch, asyncio.TimeoutError())
    assert st == 503 and d["code"] == "timeout" and "База" not in d["error"]


def test_an_unknown_failure_keeps_the_wizard_phrase(monkeypatch):
    st, d = _create_auto_reply(monkeypatch, KeyError("x"))
    assert st == 500 and d["code"] == "error"
    assert d["error"] == "Не удалось создать автоответ"


def test_fallback_never_hides_a_known_reason():
    body = json.loads(R.response(asyncpg.UniqueViolationError("d"), fallback="Не вышло").body)
    assert body["code"] == "duplicate" and body["error"] != "Не вышло"
    body = json.loads(R.response(KeyError("x")).body)
    assert body["error"] == R.GENERIC


def test_no_bot_route_answers_an_exception_without_its_reason():
    src = inspect.getsource(mini_app_bots)
    assert "_err(_INTERNAL_ERROR, 500)" not in src
    assert src.count("_owner_reason.response(") >= 45
    # Оставшиеся ответы 500 без исключения: пустой результат INSERT или
    # очереди, отказ Telegram — причина в самом тексте.
    bare = [ln for ln in src.splitlines() if "_err(" in ln and ", 500)" in ln]
    assert len(bare) <= 4, bare
