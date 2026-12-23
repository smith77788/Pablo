"""Мастер менеджера продаж говорит причину, а не «Повторите позже» (A6).

Любое исключение в маршрутах менеджера продаж давало «Внутренняя ошибка
сервера. Повторите позже.» Большая часть их — понятный случай: такая запись
уже есть, текст длиннее поля, число не влезает, связанная запись удалена,
база не ответила. Теперь ответ несёт русскую причину и код; неизвестное
остаётся общей фразой.
"""
from __future__ import annotations

import asyncio
import inspect
import json

import asyncpg
import pytest

from services import mini_app_sales, mini_app_sales_setup
from services import owner_reason as R


@pytest.mark.parametrize("exc, status, code", [
    (asyncpg.UniqueViolationError("dup"), 409, "duplicate"),
    (asyncpg.StringDataRightTruncationError("long"), 400, "too_long"),
    (asyncpg.NumericValueOutOfRangeError("big"), 400, "out_of_range"),
    (asyncpg.ForeignKeyViolationError("fk"), 409, "gone"),
    (asyncio.TimeoutError(), 503, "db_unavailable"),
    (asyncpg.TooManyConnectionsError("many"), 503, "db_unavailable"),
    (ConnectionResetError(), 503, "db_unavailable"),
])
def test_each_known_failure_has_its_reason(exc, status, code):
    r = R.classify(exc)
    assert (r.status, r.code) == (status, code)
    assert r.message != R.GENERIC and "Повторите позже" not in r.message


@pytest.mark.parametrize("exc", [
    KeyError("x"),
    # Нарушение CHECK/NOT NULL и неверный формат чаще даёт служебная запись
    # (аудит, журнал), а не поле владельца: «проверьте поля» было бы неправдой.
    asyncpg.CheckViolationError("check"),
    asyncpg.NotNullViolationError("null"),
    asyncpg.InvalidTextRepresentationError("fmt"),
])
def test_an_unknown_or_ambiguous_failure_stays_generic(exc):
    r = R.classify(exc)
    assert (r.status, r.message, r.code) == (500, R.GENERIC, "error")


def test_the_response_carries_reason_and_code():
    resp = R.response(asyncpg.UniqueViolationError("dup"))
    assert resp.status == 409
    body = json.loads(resp.body)
    assert body["code"] == "duplicate" and "уже есть" in body["error"]


def test_no_sales_route_answers_the_bare_generic_error():
    for mod in (mini_app_sales, mini_app_sales_setup):
        src = inspect.getsource(mod)
        assert "_err(_INTERNAL_ERROR, 500)" not in src
        assert "_owner_reason.response(exc)" in src
