"""Собрать базу из баз можно из мини-аппа, а не только из бота.

`services/audience_ops` (объединить / вычесть / снять дубли) звал один вход —
экран разбора в боте. В мини-аппе базы было ВИДНО («Запуски»), в рассылку и
инвайт они уходили, а собрать из них новую было нечем: «эта группа минус те,
кому уже писали» — обычный шаг перед рассылкой, и за ним владелец уходил в
бота. Тот же класс, что ручка без кнопки.

Проверяется и то, чего в движке нет: порядок баз у вычитания (основная —
первая выбранная), отказ на базе, вычитаемой из самой себя, и то, что текст
результата печатает СЕРВЕР — число людей в новой базе знает только он.
"""
from __future__ import annotations

import json
import re

import pytest

from tests.miniapp_source import api_function, api_routes, js_function, miniapp_everything


def test_the_route_exists():
    assert "/api/miniapp/parser/runs/combine" in api_routes(), \
        "ручки сборки базы нет"


def test_the_handler_leans_on_the_engine_and_not_on_its_own_sql():
    body = api_function("parser_runs_combine")
    assert "_get_uid(request)" in body and '"Unauthorized", 401' in body
    for fn in ("merge_runs", "exclude_runs", "dedup_run"):
        assert fn in body, f"ручка не зовёт {fn}"
    # Свой INSERT/SELECT здесь означал бы вторую реализацию set-операций рядом
    # с движком — и свой скоуп владельца вместо `_owned_run_ids`.
    assert "INSERT INTO" not in body and "parsed_audiences" not in body, \
        "ручка пишет свой SQL вместо движка audience_ops"
    assert "AudienceOpError" in body, \
        "отказ движка уйдёт пятисоткой вместо русского 400"


@pytest.fixture
def post(monkeypatch):
    from unittest.mock import AsyncMock

    from aiohttp import web
    from aiohttp.test_utils import make_mocked_request
    from services import mini_app_api, mini_app_parser

    pool = AsyncMock()
    monkeypatch.setattr(mini_app_api, "_get_uid", lambda request: 42)
    app = web.Application()
    mini_app_parser.setup_routes(app, pool)
    route = next(r for r in app.router.routes()
                 if r.resource.canonical == "/api/miniapp/parser/runs/combine")

    async def _post(body):
        req = make_mocked_request("POST", route.resource.canonical)
        req.json = AsyncMock(return_value=body)
        resp = await route.handler(req)
        return resp, json.loads(resp.text)

    return _post


@pytest.fixture
def ops(monkeypatch):
    from unittest.mock import AsyncMock

    from services import audience_ops

    calls = {}
    for name in ("merge_runs", "exclude_runs", "dedup_run"):
        mock = AsyncMock(return_value={"run_id": 777, "count": 12})
        calls[name] = mock
        monkeypatch.setattr(audience_ops, name, mock)
    return calls


@pytest.mark.asyncio
@pytest.mark.parametrize("body,why", [
    ({"op": "umnozhit"}, "неизвестная операция"),
    ({"op": "merge", "run_ids": [5]}, "одна база для объединения"),
    ({"op": "exclude", "base_run_id": 5}, "вычитание без минус-баз"),
    ({"op": "exclude", "minus_run_ids": [6]}, "вычитание без основной базы"),
    ({"op": "exclude", "base_run_id": 5, "minus_run_ids": [5]}, "база минус она же"),
    ({"op": "dedup"}, "дедуп без базы"),
])
async def test_nonsense_is_refused_in_russian_and_nothing_is_built(post, ops, body, why):
    resp, data = await post(body)
    assert resp.status == 400, f"{why}: прошло вместо отказа"
    assert re.search(r"[а-яА-Я]", data.get("error", "")), f"{why}: отказ не по-русски"
    for mock in ops.values():
        mock.assert_not_awaited()


@pytest.mark.asyncio
async def test_the_first_chosen_base_is_the_one_others_are_subtracted_from(post, ops):
    resp, data = await post({"op": "exclude", "base_run_id": 5,
                             "minus_run_ids": [6, 7]})
    assert resp.status == 200, data
    args = ops["exclude_runs"].await_args.args
    assert args[1] == 42, "вычитание ушло не по владельцу запроса"
    assert args[2] == 5 and args[3] == [6, 7], \
        "порядок баз потерян: вычитают не из той базы"


@pytest.mark.asyncio
async def test_a_merge_keeps_the_whole_chosen_set(post, ops):
    resp, _ = await post({"op": "merge", "run_ids": [5, 6, 5, 7]})
    assert resp.status == 200
    # Дубль в выборе — не третья база: повтор id схлопывается, иначе движок
    # посчитал бы «выбрано три» там, где база одна и та же.
    assert ops["merge_runs"].await_args.args[2] == [5, 6, 7]


@pytest.mark.asyncio
async def test_the_result_says_how_many_people_are_in_the_new_base(post, ops):
    resp, data = await post({"op": "dedup", "run_id": 9})
    assert resp.status == 200
    assert data["run_id"] == 777 and data["count"] == 12
    assert "12" in data["message"], data["message"]


@pytest.mark.asyncio
async def test_an_empty_result_is_not_dressed_up_as_a_base(post, monkeypatch):
    from unittest.mock import AsyncMock

    from services import audience_ops

    monkeypatch.setattr(audience_ops, "merge_runs",
                        AsyncMock(return_value={"run_id": 5, "count": 0}))
    resp, data = await post({"op": "merge", "run_ids": [1, 2]})
    assert resp.status == 200
    assert data["count"] == 0
    assert "никого" in data["message"], data["message"]


@pytest.mark.asyncio
async def test_an_engine_refusal_is_a_russian_four_hundred(post, monkeypatch):
    from unittest.mock import AsyncMock

    from services import audience_ops

    monkeypatch.setattr(audience_ops, "merge_runs", AsyncMock(
        side_effect=audience_ops.AudienceOpError("для объединения нужны минимум 2 ваши базы")))
    resp, data = await post({"op": "merge", "run_ids": [1, 2]})
    assert resp.status == 400, "отказ движка ушёл пятисоткой"
    assert "минимум 2" in data["error"], data


def test_the_parser_screen_has_the_door():
    src = miniapp_everything()
    assert 'onclick="toggleAudOps()"' in src, "кнопки сборки базы на экране нет"
    for fn in ("toggleAudOps", "renderAudOps", "audOpsPick", "audOpsRun"):
        assert re.search(r"function\s+" + fn + r"\s*\(", src), f"нет функции {fn}"
    assert 'id="audOpsBox"' in src, "выбору баз некуда вставиться"


def test_the_button_sends_what_the_owner_picked():
    body = js_function("audOpsRun")
    assert "/api/miniapp/parser/runs/combine" in body, "кнопка зовёт не ту ручку"
    for part in ("base_run_id: sel[0]", "minus_run_ids: sel.slice(1)", "run_ids: sel"):
        assert part in body, f"в запрос не уходит {part}"
    assert "askConfirm" in body, "новая база собирается без подтверждения"
    assert "d.message" in body, "экран печатает свой текст вместо серверного"
    assert "loadParserRuns()" in body, "после сборки список баз не обновляется"


def test_the_screen_refuses_impossible_combinations_before_the_request():
    body = js_function("audOpsRun")
    # Отказ на экране — не замена серверной проверке, а то, что владелец видит
    # сразу: «вычесть» на одной выбранной базе иначе уходит в 400 на сервер.
    assert "sel.length < 2" in body and "sel.length !== 1" in body, \
        "экран отправляет невозможные комбинации на сервер"
