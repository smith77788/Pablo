"""Метки аккаунтов — ОДИН источник правды, и это тот, по которому выбирают.

Их было два. Бот (одиночный редактор метк и
`account_bulk_attrs.add_role/remove_role`) писал в массив `tg_accounts.tags[]`,
а мини-апп (чипы фильтра, масс-действия «поставить/снять тег», подсчёт) — в
отдельную таблицу `account_tags`. Дверь выбора аккаунтов для КАЖДОЙ операции
(`services/flood_engine`: `a.tags @> $N::text[]`) читает только массив.

Значит метка, поставленная в приложении, для операций не существовала:
владелец помечал аккаунты «рассылка», просил операцию взять их по метке — и
получал пустой набор, а экран при этом честно показывал метку на строке. Это
самый дорогой вид расхождения: интерфейс говорит правду о себе и неправду о
том, что произойдёт.

schema_v424 доливает таблицу в массив и удаляет её, а приложение читает и
пишет только массив — тем же выражением, что и дверь выбора.
"""
from __future__ import annotations

import json
import os
import re

import pytest

from tests.miniapp_source import api_function, api_source

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _read(rel: str) -> str:
    with open(os.path.join(ROOT, rel), encoding="utf-8") as fh:
        return fh.read()


def test_no_live_code_touches_the_second_store():
    """Храповик: таблица удалена, и обращаться к ней больше неоткуда."""
    import pathlib

    root = pathlib.Path(ROOT)
    bad = []
    for path in (sorted((root / "services").rglob("*.py"))
                 + sorted((root / "bot").rglob("*.py"))
                 + sorted((root / "database").rglob("*.py"))
                 + sorted((root / "mini_app").rglob("*.js"))):
        src = path.read_text(encoding="utf-8", errors="replace")
        for i, line in enumerate(src.splitlines(), 1):
            if "account_tags" not in line:
                continue
            # Упоминание в комментарии — это история правки, а не обращение.
            stripped = line.strip()
            if stripped.startswith("#") or stripped.startswith("//"):
                continue
            if "update_account_tags" in line:
                continue  # одиночная правка метк, пишет в МАССИВ
            bad.append(f"{path.relative_to(root)}:{i}")
    assert not bad, (
        "кто-то снова работает с таблицей account_tags: её метки не видит "
        "дверь выбора аккаунтов для операций\n  " + "\n  ".join(bad))


def test_the_probe_sees_a_live_example():
    """Проба измерителя: правку метк в МАССИВЕ он находить обязан."""
    src = _read("database/db.py")
    assert "UPDATE tg_accounts SET tags=$1" in src, \
        "одиночная правка метк больше не пишет в массив — правило устарело"


def test_the_screen_filters_by_the_same_array_the_selection_reads():
    where = api_function("_accounts_where")
    assert "tags,'{{}}') @> ARRAY[" in where, \
        "срез по метке читает не массив tg_accounts.tags"
    assert "FROM account_tags" not in where, "срез всё ещё читает вторую таблицу"
    # Та же форма, что у двери выбора: один индекс, один набор.
    sel = _read("services/flood_engine.py")
    assert "a.tags @> $" in sel, \
        "дверь выбора аккаунтов перестала читать массив — проверьте обе стороны"


def test_the_tag_chips_count_the_array():
    body = api_function("accounts_tags")
    assert "unnest(a.tags)" in body, "чипы метк считают не массив"
    assert "account_tags" not in body


def test_the_row_brings_its_own_tags():
    body = api_function("accounts")
    assert "COALESCE(tags, '{{}}') AS tags" in body, \
        "метки строки не выбираются вместе со строкой"
    assert "FROM account_tags" not in body, "остался отдельный запрос во вторую таблицу"


@pytest.fixture
def mass(monkeypatch):
    from unittest.mock import AsyncMock

    from aiohttp import web
    from aiohttp.test_utils import make_mocked_request
    from services import mini_app_accounts, mini_app_api

    pool = AsyncMock()
    monkeypatch.setattr(mini_app_api, "_get_uid", lambda request: 42)
    monkeypatch.setattr(mini_app_api, "_safe_fetch",
                        AsyncMock(return_value=[{"id": 5}, {"id": 6}]))
    app = web.Application()
    mini_app_accounts.setup_routes(app, pool)
    route = next(r for r in app.router.routes()
                 if r.resource.canonical == "/api/miniapp/accounts/mass")

    async def _post(body):
        req = make_mocked_request("POST", route.resource.canonical)
        req.json = AsyncMock(return_value=body)
        resp = await route.handler(req)
        return resp, json.loads(resp.text)

    return _post


@pytest.fixture
def doors(monkeypatch):
    from unittest.mock import AsyncMock

    from services import account_bulk_attrs

    mocks = {}
    for name, ret in (("add_role", 2), ("remove_role", 1),
                      ("set_gender", 2), ("regenerate_versions", 2)):
        m = AsyncMock(return_value=ret)
        mocks[name] = m
        monkeypatch.setattr(account_bulk_attrs, name, m)
    return mocks


@pytest.mark.asyncio
async def test_putting_a_tag_goes_through_the_shared_door(mass, doors):
    resp, data = await mass({"op": "add_tag", "account_ids": [5, 6], "value": " Рассылка "})
    assert resp.status == 200, data
    args = doors["add_role"].await_args.args
    assert args[1] == 42 and args[2] == [5, 6]
    # Метка нормализуется ТОЙ ЖЕ дверью, что у бота: иначе «Рассылка» и
    # «рассылка» стали бы двумя разными метками в одном массиве.
    assert args[3] and args[3].strip() == args[3]
    # Отвечаем числом РЕАЛЬНО изменённых, а не размером выбора: у метки,
    # которая уже стоит, строк не меняется, и «поставлено 6» было бы ложью.
    assert data["count"] == 2 and data["selected"] == 2


@pytest.mark.asyncio
async def test_removing_a_tag_goes_through_the_shared_door(mass, doors):
    resp, data = await mass({"op": "remove_tag", "account_ids": [5, 6], "value": "прогрев"})
    assert resp.status == 200
    assert doors["remove_role"].await_args.args[3] == "прогрев"
    assert data["count"] == 1


@pytest.mark.asyncio
async def test_a_tag_without_a_value_is_refused(mass, doors):
    resp, _ = await mass({"op": "add_tag", "account_ids": [5, 6], "value": "   "})
    assert resp.status == 400
    doors["add_role"].assert_not_awaited()


@pytest.mark.asyncio
async def test_gender_is_set_in_bulk(mass, doors):
    resp, data = await mass({"op": "set_gender", "account_ids": [5, 6], "value": "f"})
    assert resp.status == 200, data
    assert doors["set_gender"].await_args.args[3] == "f"
    assert data["count"] == 2


@pytest.mark.asyncio
async def test_an_unknown_gender_is_refused_in_russian(mass, monkeypatch):
    from unittest.mock import AsyncMock

    from services import account_bulk_attrs

    # Движок сам отвергает мусор — ручка обязана превратить это в русский 400,
    # а не в пятисотку.
    monkeypatch.setattr(account_bulk_attrs, "set_gender",
                        AsyncMock(side_effect=ValueError("пол должен быть 'm' или 'f'")))
    resp, data = await mass({"op": "set_gender", "account_ids": [5], "value": "x"})
    assert resp.status == 400
    assert re.search(r"[а-яА-Я]", data["error"]), data


@pytest.mark.asyncio
async def test_device_fingerprints_are_regenerated_in_bulk(mass, doors):
    resp, data = await mass({"op": "regen_versions", "account_ids": [5, 6]})
    assert resp.status == 200, data
    assert doors["regenerate_versions"].await_args.args[2] == [5, 6]
    assert data["count"] == 2


@pytest.mark.parametrize("op,branch", [
    ("add_tag", 'op in ("add_tag", "remove_tag")'),
    ("set_gender", 'op == "set_gender"'),
    ("regen_versions", 'op == "regen_versions"'),
])
def test_the_platform_scope_never_touches_foreign_accounts(op, branch):
    """Эти действия пишут ЛОКАЛЬНЫЕ поля аккаунта, и у чужих их менять незачем.

    Проверяется по исходнику, а не прогоном: платформенный срез включается
    только после проверки прав (`_body_wants_platform_scope`), то есть
    подделать его телом запроса нельзя — стенд прошёл бы и без отказа, ничего
    не доказав.
    """
    body = api_function("accounts_mass")
    start = body.index("if " + branch)
    chunk = body[start:start + 1400]
    assert "if admin:" in chunk and "return _err(" in chunk, \
        f"{op}: ветка не отказывает платформенному срезу"


def test_the_migration_merges_before_it_drops():
    sql = _read("schema_v424_account_tags_single_store.sql")
    merge = sql.index("UPDATE tg_accounts")
    drop = sql.index("DROP TABLE")
    assert merge < drop, \
        "таблицу удаляют до слияния — метки владельцев пропали бы навсегда"
    assert "DISTINCT" in sql, "слияние оставит дубли в массиве"
    assert "COALESCE(a.tags" in sql, "слияние затрёт метки, которые уже в массиве"


def test_the_fleet_screen_has_both_new_actions():
    src = _read("mini_app/screens/resource_actions.js")
    assert "runAccGender" in src and "runAccRegenVersions" in src, \
        "новых масс-действий нет в меню действий над выбранными"
    tools = _read("mini_app/screens/fleet_tools.js")
    for fn in ("runAccGender", "runAccRegenVersions"):
        assert re.search(r"function\s+" + fn + r"\s*\(", tools), f"нет функции {fn}"
    assert "askConfirm" in tools.split("function runAccRegenVersions")[1], \
        "перегенерация отпечатка идёт без подтверждения"
