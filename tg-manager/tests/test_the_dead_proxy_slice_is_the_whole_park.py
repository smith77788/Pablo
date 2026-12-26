"""Срез пула прокси считает сервер, а не загруженная страница.

РАЗРЫВ. Вкладки «🟢 Живые / 🔴 Мёртвые / 🛟 Резерв» на экране «Пул прокси»
резали МАССИВ, который уже лежал в браузере (`_ppFiltered`), а список
приезжает страницами по `PP_PAGE`. У владельца с парком больше страницы
«Мёртвые» показывали мёртвых только среди загруженных: остальные были не
видны, пока вручную не догрузишь весь парк кнопкой «Загрузить ещё». Полоска
«Мёртвые» в командном центре ведёт на этот же экран и обещает именно срез —
и обещание не выполнялось. Хуже того, «показано N из M» считало M по всему
парку, так что под вкладкой «Мёртвые» строка звала догружать живых.

ЧТО ТЕПЕРЬ. `GET /api/miniapp/proxies` принимает `state=alive|dead|backup|
unchecked`: и выборка, и `total` идут под этим условием, а `counts` остаются
числами по всему парку — плитка «Всего» обязана называть парк, иначе под
срезом выходит «живых 3 из 3». Экран шлёт срез на сервер и перезагружает
список при смене вкладки.

Поиск остался на клиенте сознательно: `proxy_url` лежит в базе
зашифрованным, искать по нему запросом нечем. Поэтому оговорка под кнопкой
«Загрузить ещё» теперь говорит только о поиске.
"""
from __future__ import annotations

import asyncio
import json

import pytest
from aiohttp import web

from services import mini_app_api as M
from tests.miniapp_source import js_function

UID = 515151

PARK = [
    {"id": 1, "is_alive": True, "is_backup": False},
    {"id": 2, "is_alive": False, "is_backup": False},
    {"id": 3, "is_alive": False, "is_backup": True},
    {"id": 4, "is_alive": None, "is_backup": False},
]


class _Pool:
    """Парк из четырёх прокси. Условие среза исполняется по-настоящему."""

    def __init__(self):
        self.queries: list[str] = []

    @staticmethod
    def _slice(q: str):
        rows = PARK
        if "is_alive IS TRUE" in q:
            rows = [r for r in rows if r["is_alive"] is True]
        elif "is_alive IS FALSE" in q:
            rows = [r for r in rows if r["is_alive"] is False]
        elif "is_alive IS NULL" in q:
            rows = [r for r in rows if r["is_alive"] is None]
        elif "is_backup, FALSE) IS TRUE" in q:
            rows = [r for r in rows if r["is_backup"]]
        return rows

    async def fetch(self, q, *a):
        self.queries.append(q)
        if "FROM user_proxies" in q:
            return [{"id": r["id"], "label": "p%d" % r["id"],
                     "proxy_url": "socks5://1.2.3.4:1080",
                     "proxy_type": "socks5", "is_active": True,
                     "is_alive": r["is_alive"], "last_check": None,
                     "created_at": None, "is_backup": r["is_backup"],
                     "latency_ms": None, "acc_count": 0}
                    for r in self._slice(q)]
        return []

    async def fetchrow(self, q, *a):
        self.queries.append(q)
        return None

    async def fetchval(self, q, *a):
        self.queries.append(q)
        if "COUNT(*) FROM user_proxies" in q:
            return len(self._slice(q))
        return 0

    async def execute(self, q, *a):
        self.queries.append(q)
        return "OK"


class _Req:
    def __init__(self, **query):
        self.headers: dict[str, str] = {}
        self.query = {k: str(v) for k, v in query.items()}
        self.query_string = "&".join(f"{k}={v}" for k, v in self.query.items())
        self.rel_url = type("U", (), {"query": self.query})()
        self.match_info: dict[str, str] = {}
        self.method = "GET"

    async def json(self):
        return {}


@pytest.fixture(autouse=True)
def _auth(monkeypatch):
    monkeypatch.setattr(M, "_get_uid", lambda r: UID)
    M._cache.clear()
    yield
    M._cache.clear()


def _get(pool, **query):
    app = web.Application()
    M.setup_routes(app, pool)
    for route in app.router.routes():
        info = route.resource.get_info() if route.resource else {}
        rpath = info.get("path") or info.get("formatter") or ""
        if route.method == "GET" and rpath == "/api/miniapp/proxies":
            resp = asyncio.run(route.handler(_Req(**query)))
            return json.loads(resp.body.decode("utf-8"))
    raise AssertionError("маршрут GET /api/miniapp/proxies не зарегистрирован")


def test_the_dead_slice_comes_from_the_database():
    d = _get(_Pool(), limit=2, offset=0, state="dead")
    ids = sorted(p["id"] for p in d["proxies"])
    assert ids == [2, 3], (
        f"срез «мёртвые» вернул {ids} — значит, режет страницу, а не парк")
    assert d["total"] == 2, (
        f"total={d['total']}: под срезом он обязан считать срез, иначе "
        "«показано 2 из 4» зовёт догружать живых")


def test_the_whole_park_number_survives_the_slice():
    d = _get(_Pool(), limit=50, offset=0, state="dead")
    assert d["counts"]["total"] == len(PARK), (
        "плитка «Всего» под срезом назвала бы сам срез: «мёртвых 2 из 2» "
        "вместо «2 из 4»")


def test_a_made_up_slice_is_not_a_filter():
    """Чужое слово в state не должно ни падать, ни молча прятать парк."""
    d = _get(_Pool(), limit=50, offset=0, state="is_alive IS FALSE OR TRUE--")
    assert d["total"] == len(PARK) and d["state"] == "all"


def test_every_tab_of_the_screen_has_a_slice_on_the_server():
    """Вкладка без серверного среза молча вернётся к резке страницы."""
    import re
    from tests.miniapp_source import miniapp_everything
    tabs = set(re.findall(r"proxyPoolFilter\('([a-z]+)'", miniapp_everything()))
    assert tabs, "вкладок среза на экране не нашлось — проверка ослепла"
    for tab in tabs - {"all"}:
        d = _get(_Pool(), limit=50, offset=0, state=tab)
        assert d["state"] == tab, (
            f"вкладка «{tab}» на сервере не срез: ответ пришёл срезом "
            f"«{d['state']}», и экран снова режет загруженное")


def test_the_screen_sends_the_slice_and_reloads_on_switch():
    qs = js_function("_ppStateQS")
    assert "state=" in qs, "экран не шлёт срез на сервер"
    for name in ("loadProxyPool", "loadMoreProxies"):
        assert "_ppStateQS()" in js_function(name), (
            f"{name} ходит за списком без среза — догрузка привезёт чужие строки")
    sw = js_function("proxyPoolFilter")
    assert "loadProxyPool()" in sw and "_proxyPoolData = []" in sw, (
        "переключение вкладки не перезагружает список с сервера")
