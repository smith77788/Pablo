"""Снять кулдаун со всего флота можно из мини-аппа, а не только из бота.

Умение было написано и подключено к ОДНОМУ входу: `account_reset.reset_all_cooled`
звал только `bot/handlers/health_dashboard.py`. В мини-аппе сброс был
поштучный, то есть на флоте с тридцатью остывающими — тридцать нажатий, и
владелец уходил делать одно и то же в бота. Это тот же класс, что «ручка без
кнопки»: возможность в движке есть, двери для владельца нет.

Проверяется четыре вещи, и каждая падала бы без правки:
  1. ручка зарегистрирована и заскоупленa по владельцу;
  2. она зовёт ОБЩУЮ дверь сброса, а не пишет пять шагов заново — именно
     разные реализации делали результат зависящим от того, откуда нажали;
  3. пустой набор отвечает честно («нечего сбрасывать»), а не «сброшено 0»;
  4. на экране флота есть кнопка, она видна только когда остывающие есть, и
     печатает текст СЕРВЕРА (он один знает «сброшено N из M»).
"""
from __future__ import annotations

import json
import re

import pytest

from tests.miniapp_source import api_function, api_routes, js_function, miniapp_everything


def test_the_route_exists():
    assert "/api/miniapp/accounts/reset_cooled" in api_routes(), \
        "ручки массового сброса кулдауна нет"


def test_the_handler_uses_the_shared_door_and_the_owner_scope():
    body = api_function("accounts_reset_cooled")
    assert "_get_uid(request)" in body and '"Unauthorized", 401' in body, \
        "ручка не проверяет владельца"
    assert "reset_all_cooled" in body and "cooled_account_ids" in body, \
        "ручка не зовёт общую дверь services/account_reset"
    # Пять шагов сброса (кулдаун в БД и в памяти, риск, acc_status, suitability)
    # переписывать нельзя: вторая реализация и была причиной расхождения.
    assert "UPDATE tg_accounts" not in body, \
        "ручка пишет сброс своим запросом вместо общей двери"


@pytest.fixture
def post(monkeypatch):
    from unittest.mock import AsyncMock

    from aiohttp import web
    from aiohttp.test_utils import make_mocked_request
    from services import mini_app_accounts, mini_app_api

    pool = AsyncMock()
    monkeypatch.setattr(mini_app_api, "_get_uid", lambda request: 42)
    app = web.Application()
    mini_app_accounts.setup_routes(app, pool)
    route = next(r for r in app.router.routes()
                 if r.resource.canonical == "/api/miniapp/accounts/reset_cooled")

    async def _post():
        req = make_mocked_request("POST", route.resource.canonical)
        req.json = AsyncMock(return_value={})
        resp = await route.handler(req)
        return resp, json.loads(resp.text)

    return _post, pool


@pytest.mark.asyncio
async def test_an_empty_fleet_is_told_there_is_nothing_to_reset(post, monkeypatch):
    _post, _pool = post
    from unittest.mock import AsyncMock

    from services import account_reset

    reset = AsyncMock(return_value=0)
    monkeypatch.setattr(account_reset, "cooled_account_ids", AsyncMock(return_value=[]))
    monkeypatch.setattr(account_reset, "reset_all_cooled", reset)
    resp, data = await _post()
    assert resp.status == 200
    assert data["reset"] == 0 and data["cooled"] == 0
    assert "нечего" in data["message"], data["message"]
    # Сбрасывать нечего — значит и трогать флот незачем.
    reset.assert_not_awaited()


@pytest.mark.asyncio
async def test_the_whole_cooled_set_is_reset_and_counted_honestly(post, monkeypatch):
    _post, _pool = post
    from unittest.mock import AsyncMock

    from services import account_reset

    monkeypatch.setattr(account_reset, "cooled_account_ids",
                        AsyncMock(return_value=[7, 8, 9]))
    # База обновила две строки из трёх — число в ответе обязано быть этим, а не
    # размером набора: «сброшено 3» на двух обновлённых и есть ложный счётчик.
    monkeypatch.setattr(account_reset, "reset_all_cooled", AsyncMock(return_value=2))
    resp, data = await _post()
    assert resp.status == 200
    assert data["reset"] == 2 and data["cooled"] == 3
    assert "2" in data["message"] and "3" in data["message"], data["message"]


@pytest.mark.asyncio
async def test_the_owner_is_the_one_whose_fleet_is_reset(post, monkeypatch):
    _post, _pool = post
    from unittest.mock import AsyncMock

    from services import account_reset

    seen = AsyncMock(return_value=1)
    monkeypatch.setattr(account_reset, "cooled_account_ids", AsyncMock(return_value=[7]))
    monkeypatch.setattr(account_reset, "reset_all_cooled", seen)
    await _post()
    assert seen.await_args.args[1] == 42, "сброс ушёл не по владельцу запроса"


@pytest.mark.asyncio
async def test_a_broken_reset_is_not_reported_as_success(post, monkeypatch):
    _post, _pool = post
    from unittest.mock import AsyncMock

    from services import account_reset

    monkeypatch.setattr(account_reset, "cooled_account_ids", AsyncMock(return_value=[7]))
    monkeypatch.setattr(account_reset, "reset_all_cooled",
                        AsyncMock(side_effect=RuntimeError("БД упала")))
    resp, _ = await _post()
    assert resp.status == 500


def test_the_fleet_screen_has_the_button():
    src = miniapp_everything()
    assert re.search(r"function\s+resetAllCooled\s*\(", src), "нет функции resetAllCooled"
    assert 'onclick="resetAllCooled()"' in src, "кнопки на экране флота нет"
    body = js_function("resetAllCooled")
    assert "/api/miniapp/accounts/reset_cooled" in body, "кнопка зовёт не ту ручку"
    assert "askConfirm" in body, "массовый сброс защиты идёт без подтверждения"
    assert "r.message" in body, \
        "кнопка печатает свой текст вместо серверного («сброшено N из M»)"
    assert "loadAccounts()" in body, "после сброса экран не обновляется"


def test_the_button_appears_only_when_there_is_something_to_reset():
    body = js_function("updateAccKpi")
    assert "resetCooledBtn" in body and "cd>0" in body.replace(" ", ""), \
        "кнопка массового сброса видна всегда или не видна никогда"
    assert "resetCooledN" in body, "в подписи кнопки нет числа остывающих"
