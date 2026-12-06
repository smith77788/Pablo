"""Срез очереди «с упавшими целями» — и его итог честен.

РАЗРЫВ. Самая дорогая форма неудачи в продукте — операция со статусом
«готово», которая не добрала половину целей (partial-fail): она выглядит
законченной, и владелец к ней не возвращается. Точечный повтор по упавшим
целям у таких операций есть с круга 15, но НАЙТИ их в очереди было нечем:
фильтры были по статусу, по типу, по периоду и по подписи, а статуса
«частично упало» не бывает и быть не может.

ПОЧЕМУ ЖИВАЯ БАЗА. Срез держится условием по ЖУРНАЛУ (`EXISTS` по
operation_log со `status='error'` и вычетом служебных строк
`operation_bus.REAL_TARGET_SQL`), а итог — отдельным `COUNT(*)` по тому же
`WHERE`. Проверка текста запроса не доказывает ни того, что Postgres его
примет, ни того, что срез и итог совпадают: ровно так уже обожглись на
пересчёте доверия.

ОТДЕЛЬНО про итог. Свод по статусам срез не учитывает — он считает по
статусу. Взять его итог значило бы написать над десятью строками «всего
200»: та же ложь, что «Посты (50)» над пятьюдесятью из восьмисот.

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
OWNER = 991872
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
    await p.execute(
        "DELETE FROM operation_log WHERE op_id IN "
        "(SELECT id FROM operation_queue WHERE owner_id=$1)", OWNER)
    await p.execute("DELETE FROM operation_queue WHERE owner_id=$1", OWNER)


IDS: dict[str, int] = {}


def _seed(pool):
    if IDS:
        return
    async def _mk():
        # Три операции: чистая, с упавшей ЦЕЛЬЮ и с упавшей СЛУЖЕБНОЙ строкой.
        for key, label in (("clean", "Чистая"), ("fell", "С упавшей целью"),
                           ("service", "Со служебным отказом")):
            IDS[key] = await pool.fetchval(
                """INSERT INTO operation_queue(owner_id, op_type, status, label,
                                               total_items, done_items, params)
                   VALUES($1,'mass_publish','done',$2,10,10,'{}'::jsonb)
                   RETURNING id""", OWNER, label)
        await pool.execute(
            "INSERT INTO operation_log(op_id, step_num, target, status, message) "
            "VALUES($1,1,'@someone','ok','готово')", IDS["clean"])
        await pool.execute(
            "INSERT INTO operation_log(op_id, step_num, target, status, message) "
            "VALUES($1,1,'@victim','error','не вышло')", IDS["fell"])
        # Служебная строка: выдача админки. Это НЕ цель, и провалом операции
        # она не является — иначе срез показал бы операцию, где не упало ни
        # одной цели.
        await pool.execute(
            "INSERT INTO operation_log(op_id, step_num, target, status, message) "
            "VALUES($1,1,'promote','error','нет прав')", IDS["service"])
    _run(_mk())


def _ask(pool, query: dict) -> dict:
    import json as _json
    from unittest.mock import patch
    from aiohttp import web
    from multidict import CIMultiDict, MultiDict
    from yarl import URL
    from services import mini_app_operations

    path = "/api/miniapp/operations"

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
        mini_app_operations.setup_routes(app, pool)
        handler = None
        for route in app.router.routes():
            info = route.resource.get_info() if route.resource else {}
            if (info.get("path") or info.get("formatter")) == path and route.method == "GET":
                handler = route.handler
                break
        assert handler, "ручка очереди не зарегистрирована"
        resp = _run(handler(_Req()))
    assert resp.status == 200, resp.text
    return _json.loads(resp.text)


def test_the_slice_shows_only_operations_whose_targets_fell(pool):
    _seed(pool)
    data = _ask(pool, {"has_errors": "1", "limit": "50", "offset": "0"})
    ids = {int(o["id"]) for o in data["operations"]}
    assert ids == {IDS["fell"]}, (
        "срез взял не те операции: чистая или служебный отказ попали внутрь. "
        "Служебная строка (выдача админки) — не цель, и провалом операции не "
        f"является. Получено: {sorted(ids)}")


def test_the_slice_total_counts_the_slice_and_not_the_queue(pool):
    _seed(pool)
    data = _ask(pool, {"has_errors": "1", "limit": "50", "offset": "0"})
    assert data["total"] == 1, (
        "итог взят из свода по статусам, который среза не знает: над одной "
        f"строкой написано «всего {data['total']}»")
    assert data["page"]["has_more"] is False
    assert data["has_errors"] is True, "экран не узнает, что срез включён"


def test_without_the_slice_the_whole_queue_comes_back(pool):
    _seed(pool)
    data = _ask(pool, {"limit": "50", "offset": "0"})
    ids = {int(o["id"]) for o in data["operations"]}
    assert set(IDS.values()) <= ids, "срез протёк в обычный список"
    assert data.get("has_errors") is None


def test_the_row_count_of_fallen_targets_matches_the_slice(pool):
    _seed(pool)
    data = _ask(pool, {"has_errors": "1", "limit": "50", "offset": "0"})
    row = data["operations"][0]
    assert int(row["err_cnt"]) == 1, (
        "цифра в строке и условие среза считаются по-разному — значок обещает "
        "одно, список показывает другое")
    assert row["retry_targets_ok"] is True, (
        "у массовой публикации в срезе пропал точечный повтор — срез ведёт "
        "в тупик: нашли упавшее и не можем догнать")
