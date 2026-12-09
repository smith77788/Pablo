"""Срез по метке аккаунта проверяется на ЖИВОЙ базе, а не только по тексту.

Проверка текста запроса не проверяет, что база его примет: у пересчёта доверия
все текстовые проверки были зелёными, пока Postgres отбивал запрос целиком
(`$1::bigint[]` против колонки uuid). Здесь новая форма среза
(`COALESCE(tags,'{}') @> ARRAY[$n]::text[]`, schema_v424) и подсчёт чипов
(`unnest(a.tags)`) идут по НАСТОЯЩЕМУ пути: запрос строит сама ручка
`/api/miniapp/accounts`, против настоящей схемы.

Запуск: поднять Postgres и задать INFRAGRAM_TEST_DSN (инструкция в
`tests/conftest.py`). Без базы файл скипается — и скип зелёным не считается.
"""
from __future__ import annotations

import asyncio
import glob
import json
import os
import re

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(
    not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")

OWNER = 991824
OTHER = 991825

_LOOP: "asyncio.AbstractEventLoop | None" = None


def _run(coro):
    global _LOOP
    if _LOOP is None or _LOOP.is_closed():
        _LOOP = asyncio.new_event_loop()
        asyncio.set_event_loop(_LOOP)
    return _LOOP.run_until_complete(coro)


@pytest.fixture(scope="module")
def stand():
    import asyncpg

    async def _boot():
        conn = await asyncpg.connect(DSN)
        files = ["schema.sql"] + sorted(
            glob.glob("schema_v*.sql"),
            key=lambda p: int(re.search(r"schema_v(\d+)", p).group(1)))
        for f in files:
            try:
                await conn.execute(open(f, encoding="utf-8").read())
            except Exception:
                pass
        await conn.close()
        return await asyncpg.create_pool(DSN, min_size=1, max_size=4)

    try:
        pool = _run(_boot())
    except Exception as exc:
        pytest.skip(f"Postgres недоступен: {str(exc)[:120]}")
    yield pool
    _run(pool.close())
    global _LOOP
    if _LOOP is not None and not _LOOP.is_closed():
        _LOOP.close()


def _seed(pool):
    async def _go():
        await pool.execute(
            "DELETE FROM tg_accounts WHERE owner_id = ANY($1::bigint[])", [OWNER, OTHER])
        ids = {}
        for owner, phone, tags in (
            (OWNER, "+70000000001", ["рассылка", "прогрев"]),
            (OWNER, "+70000000002", ["рассылка"]),
            (OWNER, "+70000000003", []),
            (OTHER, "+70000000004", ["рассылка"]),
        ):
            ids[phone] = await pool.fetchval(
                "INSERT INTO tg_accounts(owner_id, phone, session_str, is_active, tags) "
                "VALUES($1,$2,'stub',TRUE,$3::text[]) RETURNING id", owner, phone, tags)
        return ids
    return _run(_go())


def _get(pool, query: str):
    """Позвать настоящую ручку списка аккаунтов с живым пулом."""
    from unittest.mock import patch

    from aiohttp import web
    from aiohttp.test_utils import make_mocked_request
    from services import mini_app_accounts

    async def _go():
        with patch("services.mini_app_api._get_uid", lambda request: OWNER):
            app = web.Application()
            mini_app_accounts.setup_routes(app, pool)
            route = next(r for r in app.router.routes()
                         if r.resource.canonical == "/api/miniapp/accounts")
            req = make_mocked_request("GET", "/api/miniapp/accounts?" + query)
            resp = await route.handler(req)
            return resp.status, json.loads(resp.text)
    return _run(_go())


def test_the_screen_slice_by_tag_really_runs_and_is_owner_scoped(stand):
    _seed(stand)
    status, data = _get(stand, "tag=рассылка&limit=50")
    assert status == 200, data
    phones = sorted(a.get("phone") or "" for a in data.get("accounts", []))
    assert phones == ["+70000000001", "+70000000002"], phones


def test_a_row_carries_the_tags_the_selection_door_reads(stand):
    _seed(stand)
    status, data = _get(stand, "tag=прогрев&limit=50")
    assert status == 200, data
    rows = data.get("accounts") or []
    assert len(rows) == 1, rows
    assert sorted(rows[0].get("tags") or []) == ["прогрев", "рассылка"], rows[0]


def test_an_unknown_tag_is_an_empty_slice_not_an_error(stand):
    _seed(stand)
    status, data = _get(stand, "tag=нетакой&limit=50")
    assert status == 200, data
    assert (data.get("accounts") or []) == []


def test_the_chips_count_the_same_array(stand):
    _seed(stand)

    async def _go():
        return await stand.fetch(
            "SELECT tag, COUNT(*) AS n FROM tg_accounts a, unnest(a.tags) AS tag "
            "WHERE a.owner_id=$1 AND tag <> '' "
            "GROUP BY tag ORDER BY COUNT(*) DESC, tag LIMIT 200", OWNER)
    counts = {r["tag"]: int(r["n"]) for r in _run(_go())}
    assert counts == {"рассылка": 2, "прогрев": 1}, counts


def test_the_shared_door_writes_the_array_the_screen_and_the_engine_read(stand):
    ids = _seed(stand)
    from services import account_bulk_attrs

    target = ids["+70000000003"]

    async def _go():
        n = await account_bulk_attrs.add_role(stand, OWNER, [target], "рассылка")
        # Повтор — ноль строк и ни одного дубля: дверь идемпотентна.
        again = await account_bulk_attrs.add_role(stand, OWNER, [target], "рассылка")
        tags = await stand.fetchval("SELECT tags FROM tg_accounts WHERE id=$1", target)
        # Та же метка видна двери выбора аккаунтов для операций — ради неё всё
        # и сводилось в один массив (services/flood_engine: a.tags @> $N).
        picked = await stand.fetch(
            "SELECT id FROM tg_accounts a WHERE a.owner_id=$1 AND a.tags @> $2::text[]",
            OWNER, ["рассылка"])
        return n, again, list(tags or []), {int(r["id"]) for r in picked}

    n, again, tags, picked = _run(_go())
    assert n == 1 and again == 0
    assert tags == ["рассылка"], tags
    assert target in picked
    status, data = _get(stand, "tag=рассылка&limit=50")
    assert target in {a["id"] for a in data.get("accounts", [])}, \
        "метка, поставленная дверью, не попадает в срез экрана"


def test_a_foreign_account_is_not_tagged_by_the_door(stand):
    ids = _seed(stand)
    from services import account_bulk_attrs

    async def _go():
        n = await account_bulk_attrs.add_role(
            stand, OWNER, [ids["+70000000004"]], "чужое")
        tags = await stand.fetchval(
            "SELECT tags FROM tg_accounts WHERE id=$1", ids["+70000000004"])
        return n, list(tags or [])

    n, tags = _run(_go())
    assert n == 0 and "чужое" not in tags
