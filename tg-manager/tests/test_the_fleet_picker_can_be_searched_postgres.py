"""Поиск по флоту в выборе аккаунтов под разогрев чата.

РАЗРЫВ. Выбор состава — это чипы, и страница их двести. У владельца с флотом
в сотни «вот тот аккаунт, с которого я уже вступал в этот чат» не находился
никак: ни поля поиска, ни отбора. Листать двести чипов глазами и есть
отсутствие функции.

Поиск идёт НА СЕРВЕРЕ и по тому, что человек видит в чипе (имя, @ник,
телефон), а итог считается ПОД ТЕМ ЖЕ условием — иначе «найдено 3 из 412»
отвечало бы на другой вопрос, чем список под ним.

ПОЧЕМУ ЖИВАЯ БАЗА. ILIKE по трём колонкам с параметром-пустышкой («$4 = ''
ИЛИ …») — ровно та форма, которую проверка текста запроса подтверждает, а
Postgres может отбить или понять иначе. Плюс надо убедиться, что итог совпал
со срезом.

КАК ЗАПУСТИТЬ — см. докстринг tests/test_invite_e2e_postgres.py; переменная
та же, INFRAGRAM_TEST_DSN.
"""
from __future__ import annotations

import asyncio
import glob
import json as _json
import os
import re

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(
    not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OWNER = 991876
PATH = "/api/miniapp/chatwarmup/accounts"
_LOOP: "asyncio.AbstractEventLoop | None" = None


def _run(coro):
    global _LOOP
    if _LOOP is None or _LOOP.is_closed():
        _LOOP = asyncio.new_event_loop()
        asyncio.set_event_loop(_LOOP)
    return _LOOP.run_until_complete(coro)


@pytest.fixture(scope="module")
def pool():
    import asyncpg

    async def _mk():
        p = await asyncpg.create_pool(DSN, min_size=1, max_size=4)
        files = ["schema.sql"] + sorted(
            glob.glob(os.path.join(ROOT, "schema_v*.sql")),
            key=lambda f: int(re.search(r"schema_v(\d+)", f).group(1)))
        for f in files:
            path = f if os.path.isabs(f) else os.path.join(ROOT, f)
            if not os.path.exists(path):
                continue
            try:
                await p.execute(open(path, encoding="utf-8").read())
            except Exception:
                pass
        return p

    try:
        p = _run(_mk())
    except Exception as exc:
        pytest.skip(f"Postgres по INFRAGRAM_TEST_DSN недоступен: {str(exc)[:120]}")
    _run(_wipe(p))
    _run(_seed(p))
    yield p
    _run(_wipe(p))
    _run(p.close())


async def _wipe(p):
    try:
        await p.execute("DELETE FROM tg_accounts WHERE owner_id=$1", OWNER)
    except Exception:
        pass


async def _seed(p):
    # Три аккаунта: по имени, по нику и по телефону — каждый находится своим.
    for phone, name, uname in (("+79990001111", "Марина", "marina_shop"),
                               ("+79990002222", "Пётр", "petr_tg"),
                               ("+79995553333", "Олег", "oleg_adm")):
        await p.execute(
            """INSERT INTO tg_accounts(owner_id, phone, first_name, username,
                                       session_str, is_active, acc_status)
               VALUES($1,$2,$3,$4,'seeded',TRUE,'active')""",
            OWNER, phone, name, uname)


def _ask(pool, query: dict) -> dict:
    from unittest.mock import patch
    from aiohttp import web
    from multidict import CIMultiDict, MultiDict
    from yarl import URL
    from services import mini_app_warmup

    class _Req:
        def __init__(self):
            self.method = "GET"
            self.path = PATH
            self.match_info = {}
            self.headers = CIMultiDict({"Authorization": "Bearer t"})
            self.query = MultiDict(query)
            self.query_string = URL(PATH).with_query(query).query_string
            self.can_read_body = False
            self.rel_url = URL(PATH).with_query(query)
            self.url = URL("https://test.local" + PATH).with_query(query)
            self.cookies = {}
            self.scheme = "https"
            self.host = "test.local"

    with patch("services.mini_app_api._get_uid", return_value=OWNER):
        app = web.Application()
        mini_app_warmup.setup_routes(app, pool)
        handler = None
        for route in app.router.routes():
            info = route.resource.get_info() if route.resource else {}
            if (info.get("path") or info.get("formatter")) == PATH and route.method == "GET":
                handler = route.handler
                break
        assert handler, "ручка выбора флота не зарегистрирована"
        resp = _run(handler(_Req()))
    assert resp.status == 200, f"{resp.status}: {resp.text[:200]}"
    return _json.loads(resp.text)


def _labels(data) -> set[str]:
    return {a["label"] for a in data["accounts"]}


def test_search_finds_an_account_by_its_name(pool):
    data = _ask(pool, {"q": "Марин"})
    assert _labels(data) == {"marina_shop"}, (
        f"поиск по имени не сработал: {sorted(_labels(data))}")


def test_search_finds_an_account_by_its_username(pool):
    data = _ask(pool, {"q": "petr"})
    assert _labels(data) == {"petr_tg"}, (
        f"поиск по @нику не сработал: {sorted(_labels(data))}")


def test_search_finds_an_account_by_its_phone(pool):
    data = _ask(pool, {"q": "5553333"})
    assert _labels(data) == {"oleg_adm"}, (
        f"поиск по телефону не сработал: {sorted(_labels(data))}")


def test_the_total_is_counted_under_the_search_not_over_the_fleet(pool):
    data = _ask(pool, {"q": "Марин"})
    assert int(data["total"]) == 1, (
        "итог посчитан по всему флоту, а список — по запросу: подпись "
        f"«найдено N» отвечает на другой вопрос (получено {data.get('total')})")
    assert data["page"]["has_more"] is False
    assert data.get("q") == "Марин", "экран не узнает, под каким запросом ответ"


def test_an_empty_search_still_returns_the_whole_fleet(pool):
    data = _ask(pool, {})
    assert len(data["accounts"]) == 3 and int(data["total"]) == 3, (
        "пустой запрос изменил прежнее поведение: без поиска список обязан "
        f"быть прежним (получено {len(data['accounts'])})")


def test_the_screen_asks_the_server_and_tells_apart_an_empty_search(pool):
    from tests.miniapp_source import js_function

    body = js_function("cwLoadAccounts")
    assert "CW_ACC_Q" in body and "q=" in body, (
        "экран ищет по загруженной странице — найдётся только то, что и так "
        "видно")
    assert "cwAccClearQ()" in body, (
        "пустой результат поиска неотличим от пустого флота: совет к ним "
        "разный — добавить аккаунты или сбросить запрос")
    search = js_function("cwAccSearch")
    assert "setTimeout" in search, (
        "запрос уходит на каждую букву — по флоту в сотни это очередь "
        "запросов вместо поиска")


def test_the_bot_memory_list_can_be_searched_too(pool):
    """Тот же разрыв в памяти ботов: список по числу фактов, поиска не было."""
    from unittest.mock import patch
    from aiohttp import web
    from multidict import CIMultiDict, MultiDict
    from yarl import URL
    from services import mini_app_content

    path = "/api/miniapp/semantic_memory"
    _run(pool.execute("DELETE FROM managed_bots WHERE added_by=$1", OWNER))
    for i, (uname, name) in enumerate((("shop_bot", "Магазин"),
                                       ("help_bot", "Поддержка"))):
        _run(pool.execute(
            """INSERT INTO managed_bots(bot_id, added_by, username, first_name,
                                        token, is_active)
               VALUES($1,$2,$3,$4,$5,TRUE)""",
            9920000 + i, OWNER, uname, name, f"1:tok{i}"))

    def ask(query):
        class _Req:
            def __init__(self):
                self.method = "GET"
                self.path = path
                self.match_info = {}
                self.headers = CIMultiDict({"Authorization": "Bearer t"})
                self.query = MultiDict(query)
                self.query_string = URL(path).with_query(query).query_string
                self.can_read_body = False
                self.rel_url = URL(path).with_query(query)
                self.url = URL("https://test.local" + path).with_query(query)
                self.cookies = {}
                self.scheme = "https"
                self.host = "test.local"

        with patch("services.mini_app_api._get_uid", return_value=OWNER):
            app = web.Application()
            mini_app_content.setup_routes(app, pool)
            handler = None
            for route in app.router.routes():
                info = route.resource.get_info() if route.resource else {}
                if (info.get("path") or info.get("formatter")) == path and route.method == "GET":
                    handler = route.handler
                    break
            assert handler, "ручка памяти ботов не зарегистрирована"
            resp = _run(handler(_Req()))
        assert resp.status == 200, f"{resp.status}: {resp.text[:200]}"
        return _json.loads(resp.text)

    found = ask({"q": "Магаз"})
    assert [b["username"] for b in found["bots"]] == ["shop_bot"], (
        f"поиск по имени бота не сработал: {found['bots']}")
    assert int(found["total"]) == 1, (
        "итог посчитан по всему парку, а список — по запросу")
    assert [b["username"] for b in ask({"q": "help"})["bots"]] == ["help_bot"], (
        "поиск по @нику бота не сработал")
    assert int(ask({})["total"]) == 2, "пустой запрос изменил прежнее поведение"
    _run(pool.execute("DELETE FROM managed_bots WHERE added_by=$1", OWNER))


def test_the_bot_memory_screen_tells_an_empty_search_from_an_empty_memory():
    from tests.miniapp_source import js_function

    body = js_function("openSemanticMemory")
    assert "SEM_Q" in body and "q=" in body, "экран не спрашивает сервер"
    assert "semClearQ()" in body and "Память пока пуста" in body, (
        "«ничего не найдено» и «память пуста» слиты в один ответ — совет к "
        "ним разный")
