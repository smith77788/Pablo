"""Журнал платформы: один, с окном, серверным фильтром и честным итогом.

РАЗРЫВ ПЕРВЫЙ — дубль. `/api/miniapp/team/audit` был СЛОВО В СЛОВО копией
`/api/miniapp/admin/audit`: тот же join operation_log с operation_queue, та
же проверка `_is_admin`, та же выдача. Отличался ровно двумя вещами — окном
7 дней вместо суток и потолком 200 вместо 100 — и к нему не вело НИ ОДНОЙ
двери. Мёртвый дубль опасен не строками, а тем, что ЖДЁТ вызова: агент,
подключающий журнал к экрану, выбирает ручку по имени и подписи, а не по
тому, кого уже зовут. Удалён, а его единственное умение (окно шире суток)
перенесено в живую ручку. Порядок тот же, что у «Быстрого поста»: сначала
перенести умение, потом удалять.

РАЗРЫВ ВТОРОЙ — две правды на одном экране. Переключатель окна (сутки / 7 /
30 дней) менял только сводку по типам, а лента всегда брала сутки и
подписывалась «за сутки». Владелец платформы переключал на 30 дней и видел
сводку за месяц рядом с лентой за сутки.

РАЗРЫВ ТРЕТИЙ — срез среза. Фильтр по типу отбирал строки среди загруженных
ста и писал «3 из 100». У владельца платформы строк журнала за сутки бывают
тысячи, то есть «3 из 100» не говорит ни о чём.

ПОЧЕМУ ЖИВАЯ БАЗА. Окно подставляется через `make_interval(days => $1)`,
фильтр — параметром, итог считается ВТОРЫМ запросом по тому же `WHERE` с
тем же join. Текст запроса тут не доказывает ни того, что Postgres его
примет, ни того, что итог совпал со срезом.

КАК ЗАПУСТИТЬ — см. докстринг tests/test_invite_e2e_postgres.py; переменная
та же, INFRAGRAM_TEST_DSN.
"""
from __future__ import annotations

import asyncio
import glob
import os
import re

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(
    not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ADMIN = 991882
OTHER = 991883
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
    yield p
    _run(_wipe(p))
    _run(p.close())


async def _wipe(p):
    for uid in (ADMIN, OTHER):
        await p.execute(
            "DELETE FROM operation_log WHERE op_id IN "
            "(SELECT id FROM operation_queue WHERE owner_id=$1)", uid)
        await p.execute("DELETE FROM operation_queue WHERE owner_id=$1", uid)


SEEDED: dict[str, int] = {}


def _seed(pool):
    if SEEDED:
        return

    async def _mk():
        # Две операции разных типов у разных владельцев: журнал платформы
        # сквозной, фильтр — по типу, а не по владельцу.
        SEEDED["publish"] = await pool.fetchval(
            """INSERT INTO operation_queue(owner_id, op_type, status, label,
                                           total_items, done_items, params)
               VALUES($1,'mass_publish','done','Публикация',3,3,'{}'::jsonb)
               RETURNING id""", ADMIN)
        SEEDED["join"] = await pool.fetchval(
            """INSERT INTO operation_queue(owner_id, op_type, status, label,
                                           total_items, done_items, params)
               VALUES($1,'bulk_join','done','Вступления',2,2,'{}'::jsonb)
               RETURNING id""", OTHER)
        # Три свежие строки и одна старая: окно обязано её отсекать.
        await pool.executemany(
            """INSERT INTO operation_log(op_id, step_num, target, status, message, created_at)
               VALUES($1,$2,$3,$4,$5,now() - interval '1 hour')""",
            [(SEEDED["publish"], 1, "@a", "ok", "ушло"),
             (SEEDED["publish"], 2, "@b", "error", "не ушло"),
             (SEEDED["join"], 1, "@c", "ok", "вступил")])
        await pool.execute(
            """INSERT INTO operation_log(op_id, step_num, target, status, message, created_at)
               VALUES($1,9,'@old','ok','давно', now() - interval '10 days')""",
            SEEDED["publish"])
        # Чужая операция того же типа полностью вытесняет наши строки с
        # первой страницы. Все 201 записи — только данные тестовой БД;
        # _wipe удалит операцию вместе с прочими строками OTHER.
        background = await pool.fetchval(
            """INSERT INTO operation_queue(owner_id, op_type, status, label,
                                           total_items, done_items, params)
               VALUES($1,'mass_publish','done','Фон теста',201,201,'{}'::jsonb)
               RETURNING id""", OTHER)
        await pool.execute(
            """INSERT INTO operation_log(op_id, step_num, target, status, message)
               SELECT $1,i,'synthetic-background-'||i,'ok','fixture'
               FROM generate_series(1,201) AS i""", background)
    _run(_mk())


def _ask(pool, query: dict, uid: int = ADMIN) -> dict:
    import json as _json
    from unittest.mock import patch
    from aiohttp import web
    from multidict import CIMultiDict, MultiDict
    from yarl import URL
    from services import mini_app_admin

    path = "/api/miniapp/admin/audit"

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

    with patch("services.mini_app_api._get_uid", return_value=uid), \
            patch("services.mini_app_api._is_admin", return_value=True):
        app = web.Application()
        mini_app_admin.setup_routes(app, pool)
        handler = None
        for route in app.router.routes():
            info = route.resource.get_info() if route.resource else {}
            if (info.get("path") or info.get("formatter")) == path and route.method == "GET":
                handler = route.handler
                break
        assert handler, "ручка журнала платформы не зарегистрирована"
        resp = _run(handler(_Req()))
    assert resp.status == 200, resp.text
    return _json.loads(resp.text)


def _mine(data: dict) -> list[dict]:
    """Только наши строки: журнал платформы сквозной, в базе есть чужие."""
    ours = set(SEEDED.values())
    return [r for r in data["audit"] if int(r["op_id"]) in ours]


def _all_pages(pool, first: dict) -> list[dict]:
    """Проверяем всё окно, не отбрасывая строки за первым LIMIT."""
    rows = []
    data = first
    total = first["total"]
    limit = first["page"]["limit"]
    days = first["days"]
    op_type = first["op_type"]
    while True:
        assert data["days"] == days
        assert data["op_type"] == op_type
        assert data["total"] == total
        page = data["page"]
        assert page["offset"] == len(rows)
        assert page["limit"] == limit
        assert page["shown"] == len(data["audit"])
        assert page["total"] == total
        assert len(data["audit"]) <= limit
        if op_type:
            assert all(row["op_type"] == op_type for row in data["audit"])
        rows.extend(data["audit"])
        assert len(rows) <= total
        assert page["has_more"] == (len(rows) < total)
        if not page["has_more"]:
            assert len(rows) == total
            return rows
        # Пустая промежуточная страница не должна зациклить сам тест.
        assert page["shown"] > 0
        query = {"days": str(days), "limit": str(limit), "offset": str(len(rows))}
        if op_type:
            query["op_type"] = op_type
        data = _ask(pool, query)


def test_the_dead_duplicate_is_gone():
    """Копия ручки удалена — не осталась «на будущее»."""
    # Источник — весь слой ручек, а не файл монолита (ручки переезжают).
    from tests.miniapp_source import api_routes, api_source

    assert "async def team_audit" not in api_source(), (
        "дубль журнала платформы вернулся")
    assert "/api/miniapp/team/audit" not in api_routes(), (
        "маршрут дубля вернулся")
    door = open(os.path.join(ROOT, "tests", "test_every_route_has_a_door.py"),
                encoding="utf-8").read()
    assert "/api/miniapp/team/audit" not in door, (
        "путь дубля остался в описи долга — опись начнёт прятать настоящие")


def test_the_window_is_the_same_one_the_screen_offers(pool):
    _seed(pool)
    day = _ask(pool, {"days": "1", "limit": "200", "offset": "0"})
    assert day["days"] == 1
    assert len(day["audit"]) == 200 and day["page"]["has_more"]
    assert not _mine(day), "фон должен вытеснить проверяемые строки с первой страницы"
    assert sorted(r["target"] for r in _mine({"audit": _all_pages(pool, day)})) == [
        "@a", "@b", "@c"], "окно суток взяло не те строки"
    month = _ask(pool, {"days": "30", "limit": "200", "offset": "0"})
    assert month["days"] == 30
    assert sorted(r["target"] for r in _mine({"audit": _all_pages(pool, month)})) == [
        "@a", "@b", "@c", "@old"], (
        "окно 30 дней не достаёт строку десятидневной давности — лента и "
        "сводка по типам снова показывают разные сроки")


def test_an_unknown_window_is_refused_not_swallowed(pool):
    from unittest.mock import patch
    from aiohttp import web
    from multidict import CIMultiDict, MultiDict
    from yarl import URL
    from services import mini_app_admin

    path = "/api/miniapp/admin/audit"

    class _Req:
        method, match_info, can_read_body, cookies = "GET", {}, False, {}
        scheme, host = "https", "test.local"

        def __init__(self, q):
            self.path = path
            self.headers = CIMultiDict({"Authorization": "Bearer t"})
            self.query = MultiDict(q)
            self.query_string = URL(path).with_query(q).query_string
            self.rel_url = URL(path).with_query(q)
            self.url = URL("https://test.local" + path).with_query(q)

    with patch("services.mini_app_api._get_uid", return_value=ADMIN), \
            patch("services.mini_app_api._is_admin", return_value=True):
        app = web.Application()
        mini_app_admin.setup_routes(app, pool)
        handler = next(r.handler for r in app.router.routes()
                       if r.method == "GET"
                       and ((r.resource.get_info().get("path")
                             or r.resource.get_info().get("formatter")) == path))
        bad = _run(handler(_Req({"days": "365"})))
        assert bad.status == 400, (
            "молча проигнорированное окно читается как сломанный фильтр")
        worse = _run(handler(_Req({"op_type": "DROP TABLE"})))
        assert worse.status == 400, "мусор в типе операции проглочен"


def test_the_type_filter_is_counted_by_the_server(pool):
    _seed(pool)
    data = _ask(pool, {"days": "1", "op_type": "mass_publish",
                       "limit": "200", "offset": "0"})
    assert data["op_type"] == "mass_publish"
    assert not _mine(data), "тот же тип вытеснил проверяемые строки с первой страницы"
    complete = _all_pages(pool, data)
    rows = _mine({"audit": complete})
    assert sorted(r["target"] for r in rows) == ["@a", "@b"], (
        "фильтр по типу взял не те строки — или он снова клиентский")
    assert all(r["op_type"] == "mass_publish" for r in complete), (
        "в срез попал чужой тип")


def test_the_page_tells_the_truth_about_what_is_left(pool):
    _seed(pool)
    whole = _ask(pool, {"days": "1", "op_type": "mass_publish",
                        "limit": "200", "offset": "0"})
    assert whole["total"] >= 2
    first = _ask(pool, {"days": "1", "op_type": "mass_publish",
                        "limit": "1", "offset": "0"})
    assert len(first["audit"]) == 1
    assert first["total"] == whole["total"], (
        "итог равен длине куска — над одной строкой написано «всего 1»")
    assert first["page"]["has_more"] is True
    assert first["page"]["total"] == whole["total"]
