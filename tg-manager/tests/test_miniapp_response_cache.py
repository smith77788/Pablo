"""Кэш ответов Mini App: повторный запрос не должен вешать соединение.

Раньше декораторы клали в кэш сам объект ``web.Response``. aiohttp помечает
отданный ответ ``_eof_sent``, и при второй отдаче ``prepare()`` возвращает
None — тело не пишется, клиент висит до таймаута. Под это попадали три главных
экрана Mini App: dashboard, bots, channels (TTL 30 с). Плюс ключ не включал
query string, поэтому вторая страница списка отдавала закэшированную первую.

Поднимаем НАСТОЯЩИЙ сервер на localhost: баг проявлялся только на реальной
отдаче ответа в сокет, на вызове хендлера напрямую его не видно.
"""
from __future__ import annotations

import asyncio
import contextlib

import pytest
from aiohttp import ClientSession, web

from services import mini_app_api as m


@pytest.fixture(autouse=True)
def _clean_cache():
    m._cache.clear()
    yield
    m._cache.clear()


@contextlib.asynccontextmanager
async def serve(handler):
    """Поднять одноручечное приложение и вернуть get(path) -> (status, json, headers)."""
    app = web.Application()
    app.router.add_get("/x", handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    session = ClientSession()

    async def get(qs: str = ""):
        # Таймаут обязателен: до фикса второй запрос висел бесконечно.
        async with await asyncio.wait_for(
            session.get(f"http://127.0.0.1:{port}/x{qs}"), timeout=5
        ) as resp:
            body = None
            with contextlib.suppress(Exception):
                body = await resp.json()
            return resp.status, body, dict(resp.headers)

    try:
        yield get
    finally:
        await session.close()
        await runner.cleanup()


async def test_cached_user_second_request_returns_body(monkeypatch):
    monkeypatch.setattr(m, "_get_uid", lambda request: 777)
    calls = []

    @m._cached_user()
    async def handler(request):
        calls.append(1)
        return m._json_resp({"n": len(calls)})

    async with serve(handler) as get:
        assert (await get())[:2] == (200, {"n": 1})
        status, body, _ = await get()
        assert status == 200
        assert body == {"n": 1}, "второй запрос должен отдать тело из кэша"
    assert len(calls) == 1, "повторный запрос не должен доходить до хендлера"


async def test_cached_user_keeps_cors_and_content_type(monkeypatch):
    monkeypatch.setattr(m, "_get_uid", lambda request: 777)

    @m._cached_user()
    async def handler(request):
        return m._json_resp({"ok": True})

    async with serve(handler) as get:
        await get()
        status, body, headers = await get()
    assert status == 200 and body == {"ok": True}
    assert headers.get("Access-Control-Allow-Origin") == "*"
    assert headers.get("Content-Type", "").startswith("application/json")


async def test_cached_user_key_includes_query(monkeypatch):
    monkeypatch.setattr(m, "_get_uid", lambda request: 777)

    @m._cached_user()
    async def handler(request):
        return m._json_resp({"offset": request.query.get("offset", "0")})

    async with serve(handler) as get:
        assert (await get("?offset=0"))[1] == {"offset": "0"}
        assert (await get("?offset=100"))[1] == {"offset": "100"}


async def test_cached_user_isolates_users(monkeypatch):
    uid = {"v": 1}
    monkeypatch.setattr(m, "_get_uid", lambda request: uid["v"])

    @m._cached_user()
    async def handler(request):
        return m._json_resp({"uid": uid["v"]})

    async with serve(handler) as get:
        assert (await get())[1] == {"uid": 1}
        uid["v"] = 2
        assert (await get())[1] == {"uid": 2}, "чужой ответ не должен утечь из кэша"


async def test_errors_are_not_cached(monkeypatch):
    monkeypatch.setattr(m, "_get_uid", lambda request: 777)
    state = {"fail": True}

    @m._cached_user()
    async def handler(request):
        if state["fail"]:
            return m._err("boom", 500)
        return m._json_resp({"ok": True})

    async with serve(handler) as get:
        assert (await get())[0] == 500
        state["fail"] = False
        assert (await get())[0] == 200, "ошибка не должна залипать на весь TTL"


async def test_anonymous_requests_are_not_cached(monkeypatch):
    monkeypatch.setattr(m, "_get_uid", lambda request: None)
    calls = []

    @m._cached_user()
    async def handler(request):
        calls.append(1)
        return m._json_resp({"n": len(calls)})

    async with serve(handler) as get:
        await get()
        await get()
    assert len(calls) == 2
    assert not m._cache


async def test_cached_global_second_request_returns_body():
    calls = []

    @m._cached("k:test")
    async def handler(request):
        calls.append(1)
        return m._json_resp({"n": len(calls)})

    async with serve(handler) as get:
        await get()
        status, body, _ = await get()
    assert status == 200 and body == {"n": 1}
    assert len(calls) == 1


def test_cache_prune_drops_expired_and_caps_size():
    import time as _t

    now = _t.time()
    snap = (200, b"{}", "application/json", "utf-8", {})
    m._cache["old"] = (now - m._CACHE_TTL - 1, snap)
    m._cache["fresh"] = (now, snap)
    m._cache_prune(now)
    assert "old" not in m._cache and "fresh" in m._cache

    for i in range(m._CACHE_MAX_ENTRIES + 50):
        m._cache[f"k{i}"] = (now + i, snap)
    m._cache_prune(now + m._CACHE_MAX_ENTRIES + 100, max_ttl=10 ** 9)
    assert len(m._cache) <= m._CACHE_MAX_ENTRIES


def test_a_cached_handler_is_not_put_on_a_route_with_a_path_parameter():
    """Ключ кэша — «имя:uid:строка_запроса», и параметра ПУТИ в нём нет.

    Пока все три кэшируемых обработчика висят на путях без параметров, это
    безвредно. Повесить такой обработчик на `/api/miniapp/channel/{id}` —
    значит отдать владельцу под одним ключом ответы про РАЗНЫЕ объекты: он
    открыл бы второй канал и увидел данные первого. Это не утечка между
    владельцами (uid в ключе есть), а подмена объекта внутри своих же данных,
    и заметить её по экрану почти нельзя.

    Проверка на уровне маршрутов, а не текста: обёртка `functools.wraps`
    сохраняет имя, поэтому кэшируемый обработчик узнаётся по наличию
    `__wrapped__` и по тому, что он объявлен кэшируемым.
    """
    import re

    from aiohttp import web as _web

    from services import mini_app_api as _M

    # ВЕСЬ API-слой, а не только монолит: кэшируемая ручка может жить в любом
    # из модулей `services/mini_app_*.py`. Пока проверка читала один файл, она
    # была наполовину слепа — и ровно так пропустила бы кэш, оставшийся без
    # своей ручки при выносе блока ботов (декоратор остался в монолите и
    # навесился на следующую функцию — PUT на пути с параметром).
    from tests.miniapp_source import api_source

    src = api_source()
    # Имена обработчиков, помеченных декоратором кэша.
    cached = set(re.findall(r"@_cached_user\([^)]*\)\s*\n\s*async def (\w+)", src))
    assert cached, "декоратор кэша перестал находиться — проверка измеряет не то"

    class _P:
        async def fetch(self, q, *a): return []
        async def fetchrow(self, q, *a): return None
        async def fetchval(self, q, *a): return None
        async def execute(self, q, *a): return "OK"

    app = _web.Application()
    _M.setup_routes(app, _P())
    offenders = []
    for route in app.router.routes():
        info = route.resource.get_info() if route.resource else {}
        path = info.get("path") or info.get("formatter") or ""
        name = getattr(route.handler, "__name__", "")
        if name in cached and "{" in path:
            offenders.append(f"{route.method} {path} → {name}")
    assert not offenders, (
        "кэшируемый обработчик стоит на пути с параметром, а параметра пути в "
        "ключе кэша нет — ответы про разные объекты лягут под один ключ:\n  "
        + "\n  ".join(offenders))


def test_a_cached_handler_is_never_put_on_a_mutating_route():
    """Кэш отвечает из памяти, не доходя до обработчика — значит мутация не произойдёт.

    Отдельная проверка от соседней, про параметр пути: та ловит подмену
    объекта, эта — потерю самого действия. Повесить `@_cached_user()` на POST
    или PUT — значит, что второй такой запрос за время жизни ключа вернёт
    владельцу прошлый ответ и НИЧЕГО не изменит в базе. По экрану это выглядит
    как успех: он нажал «включить», увидел ответ, а переключатель не
    переключился.

    Так и случилось при выносе блока ботов: границы функции брались по
    `lineno`, а у декорированной функции `lineno` указывает на `def`, поэтому
    `@_cached_user()` остался в монолите и навесился на следующую функцию —
    `toggle_auto_reply`, то есть PUT. Проверка по маршрутам, а не по тексту:
    только маршрут знает метод.
    """
    import re

    from aiohttp import web as _web

    from services import mini_app_api as _M
    from tests.miniapp_source import api_source

    cached = set(re.findall(r"@_cached_user\([^)]*\)\s*\n\s*async def (\w+)", api_source()))
    assert cached, "декоратор кэша перестал находиться — проверка измеряет не то"

    class _P:
        async def fetch(self, q, *a): return []
        async def fetchrow(self, q, *a): return None
        async def fetchval(self, q, *a): return None
        async def execute(self, q, *a): return "OK"

    app = _web.Application()
    _M.setup_routes(app, _P())
    offenders = [
        f"{route.method} {(route.resource.get_info() if route.resource else {}).get('path') or (route.resource.get_info() if route.resource else {}).get('formatter') or ''} → {getattr(route.handler, '__name__', '')}"
        for route in app.router.routes()
        if getattr(route.handler, "__name__", "") in cached
        and route.method not in ("GET", "HEAD")
    ]
    assert not offenders, (
        "кэшируемый обработчик стоит на мутирующем маршруте — повторный "
        "запрос вернётся из кэша и действие не выполнится:\n  "
        + "\n  ".join(offenders))


# ── Тяжёлые сводки: прошлый ответ сразу, свежий — в фоне ────────────────────
#
# Экраны «Аналитика», «Самопиар», «Когорты», «Цели роста» считаются по всем
# подписчикам владельца секундами (на стенде с 1,5 млн подписчиков — до 6 с),
# и раньше каждое открытие через 30 секунд снова ждало полный расчёт. Плюс два
# одновременных открытия считали одно и то же дважды — ровно когда база и так
# медленная. Три свойства ниже держат обе стороны: скорость (запас и один
# полёт) и правду (своё действие владелец видит сразу).


async def test_stale_answer_is_served_at_once_and_refreshed_in_background(monkeypatch):
    monkeypatch.setattr(m, "_get_uid", lambda request: 777)
    calls = []

    @m._cached_user(ttl=0, stale=60)
    async def handler(request):
        calls.append(1)
        return m._json_resp({"n": len(calls)})

    async with serve(handler) as get:
        assert (await get())[:2] == (200, {"n": 1})
        # Запись уже «несвежая» (ttl=0), но в запасе: ответ — прошлый, сразу.
        assert (await get())[:2] == (200, {"n": 1})
        for _ in range(50):
            if len(calls) >= 2:
                break
            await asyncio.sleep(0.01)
        assert len(calls) == 2, "в фоне не запустилось обновление записи"
        await asyncio.sleep(0.05)
        assert (await get())[:2] == (200, {"n": 2}), "фоновое обновление не легло в кэш"


async def test_identical_requests_share_one_computation(monkeypatch):
    monkeypatch.setattr(m, "_get_uid", lambda request: 777)
    calls = []

    @m._cached_user(ttl=30, stale=300)
    async def handler(request):
        calls.append(1)
        await asyncio.sleep(0.2)
        return m._json_resp({"n": len(calls)})

    async with serve(handler) as get:
        answers = await asyncio.gather(get(), get(), get())
    assert [a[:2] for a in answers] == [(200, {"n": 1})] * 3
    assert len(calls) == 1, (
        f"три одновременных открытия посчитали сводку {len(calls)} раз(а) — "
        "одинаковые тяжёлые запросы должны ждать первый")


async def test_answer_computed_before_owners_change_is_not_cached(monkeypatch):
    """Расчёт начался ДО действия владельца, закончился ПОСЛЕ сброса кэша.

    Без поколения он дописывал в кэш снимок, снятый до действия, и владелец
    ещё весь срок записи (до пяти минут с запасом) видел своё действие
    невыполненным — ровно то, от чего сброс после мутации и защищает.
    """
    monkeypatch.setattr(m, "_get_uid", lambda request: 777)
    release = asyncio.Event()
    calls = []

    @m._cached_user(ttl=30, stale=300)
    async def handler(request):
        calls.append(1)
        await release.wait()
        return m._json_resp({"n": len(calls)})

    async with serve(handler) as get:
        first = asyncio.ensure_future(get())
        for _ in range(100):
            if calls:
                break
            await asyncio.sleep(0.01)
        m._cache_drop_user(777)          # владелец что-то изменил
        release.set()
        assert (await first)[:2] == (200, {"n": 1})
        assert (await get())[:2] == (200, {"n": 2}), (
            "в кэш лёг ответ, снятый до изменения данных")
