"""Экспорт своих каналов и ссылок на них («⋯ Ещё» на экране каналов).

Владелец просил выгрузить СВОИ каналы со ссылками. Сторожим три вещи:
в выгрузку не попадают чужие каналы (аккаунт только подписчик), ссылка
строится правильно и для публичного, и для приватного канала, а кнопка
в меню реально ведёт на ручку сервера.
"""
from __future__ import annotations

import asyncio
import csv
import io
import json
from urllib.parse import urlencode

import pytest
from aiohttp import web

from services import mini_app_api as M
from services import mini_app_channels as C
from tests.miniapp_source import miniapp_source

UID = 404404


class _Pool:
    def __init__(self, rows):
        self.rows = rows
        self.calls: list[tuple[str, tuple]] = []

    async def fetch(self, q, *a):
        self.calls.append((q, a))
        return self.rows

    async def fetchrow(self, q, *a):
        self.calls.append((q, a))
        return None

    async def fetchval(self, q, *a):
        self.calls.append((q, a))
        return 0

    async def execute(self, q, *a):
        return "OK"


class _Req:
    def __init__(self, **query):
        self.rel_url = type("U", (), {"query": dict(query)})()
        self.headers: dict[str, str] = {}
        self.query = dict(query)
        self.query_string = urlencode(query)
        self.path = "/api/miniapp/channels/export"


def _handler(pool):
    app = web.Application()
    M.setup_routes(app, pool)
    for route in app.router.routes():
        info = route.resource.get_info() if route.resource else {}
        if route.method == "GET" and info.get("path") == "/api/miniapp/channels/export":
            return route.handler
    raise AssertionError("ручка /api/miniapp/channels/export не зарегистрирована")


@pytest.fixture(autouse=True)
def _auth(monkeypatch):
    monkeypatch.setattr(M, "_get_uid", lambda r: UID)
    M._cache.clear()
    yield
    M._cache.clear()


ROWS = [
    {"channel_id": 1234567890, "username": "my_news", "title": "Новости", "member_count": 50,
     "type": "channel", "is_creator": True, "is_admin": True, "tg_blocked_at": None},
    {"channel_id": -1001987654321, "username": None, "title": "Закрытый", "member_count": 7,
     "type": "channel", "is_creator": False, "is_admin": True, "tg_blocked_at": None},
    {"channel_id": 555, "username": "https://t.me/old_style", "title": "Старый", "member_count": 1,
     "type": "channel", "is_creator": True, "is_admin": True, "tg_blocked_at": None},
]


def _call(rows, **query):
    pool = _Pool(rows)
    resp = asyncio.run(_handler(pool)(_Req(**query)))
    return pool, resp


def test_only_own_channels_go_into_the_export():
    pool, _ = _call(ROWS)
    q = next(q for q, _ in pool.calls if "ORDER BY lower" in q)
    assert "(is_creator IS TRUE OR is_admin IS TRUE)" in q, "в выгрузку попадут чужие каналы"
    assert "NOT type IN ('supergroup','group','chat')" in q, "по умолчанию — только каналы"


def test_owner_only_and_all_kinds():
    pool, _ = _call(ROWS, role="owner", kind="all")
    q = next(q for q, _ in pool.calls if "ORDER BY lower" in q)
    assert "is_creator IS TRUE" in q and "is_admin IS TRUE)" not in q
    assert "type IN" not in q


def test_csv_has_working_links():
    _, resp = _call(ROWS)
    assert resp.content_type == "text/csv"
    assert "attachment" in resp.headers["Content-Disposition"]
    table = list(csv.reader(io.StringIO(resp.text.lstrip("\ufeff"))))
    assert table[0][3] == "Ссылка"
    links = {r[0]: r[3] for r in table[1:]}
    assert links["Новости"] == "https://t.me/my_news"
    assert links["Закрытый"] == "https://t.me/c/1987654321"
    assert links["Старый"] == "https://t.me/old_style", "префикс @/t.me не срезан"
    private = next(r for r in table[1:] if r[0] == "Закрытый")
    assert "только участникам" in private[7]
    assert private[2] == "Администратор"


def test_json_for_copying_links():
    _, resp = _call(ROWS, format="json")
    d = json.loads(resp.body.decode())
    assert d["total"] == 3 and d["truncated"] is False
    assert [i["link"] for i in d["items"]][0] == "https://t.me/my_news"


def test_basic_group_has_no_fake_link():
    out = C._export_link({"channel_id": 4242, "username": None, "type": "group"})
    assert out["link"] == "" and out["note"]


def test_menu_button_reaches_the_server_export():
    src = miniapp_source()
    assert "value: 'export'" in src and "exportMyChannels()" in src
    assert "/api/miniapp/channels/export?kind=channel" in src
    assert "/api/miniapp/channels/export?kind=all" in src


def test_at_prefixed_username_is_cleaned():
    out = C._export_link({"channel_id": 1, "username": "@my_name", "type": "channel"})
    assert out["link"] == "https://t.me/my_name"
