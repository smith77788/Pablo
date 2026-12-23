"""Причина отказа для владельца вместо общего «Повторите позже» (A6).

Мастера мини-аппа (менеджер продаж и другие) ловили любое исключение одной
веткой и отвечали «Внутренняя ошибка сервера. Повторите позже.» Человек не
понимал, что не так с его вводом, повторял то же самое и писал жалобу. Так было
с «О бизнесе» (#948). Большая часть таких исключений — не поломка сервера, а
понятный случай: такая запись уже есть, текст длиннее поля, число не влезает,
связанная запись уже удалена, база не ответила вовремя. Здесь они переводятся
в русскую фразу с кодом итога; подробности по-прежнему уходят в журнал.
Неизвестное остаётся общей фразой: выдумывать причину нельзя.
"""
from __future__ import annotations

import asyncio
from typing import NamedTuple

import asyncpg

GENERIC = "Внутренняя ошибка сервера. Повторите позже."


class Reason(NamedTuple):
    status: int
    message: str
    code: str


_BY_TYPE: tuple[tuple[tuple[type, ...], Reason], ...] = (
    ((asyncpg.UniqueViolationError,),
     Reason(409, "Такая запись уже есть — проверьте, не добавлена ли она раньше", "duplicate")),
    ((asyncpg.StringDataRightTruncationError,),
     Reason(400, "Текст длиннее, чем помещается в поле, — сократите его и сохраните снова",
            "too_long")),
    ((asyncpg.NumericValueOutOfRangeError,),
     Reason(400, "Число слишком большое для этого поля", "out_of_range")),
    ((asyncpg.NotNullViolationError,),
     Reason(400, "Не заполнено обязательное поле", "required")),
    ((asyncpg.CheckViolationError,),
     Reason(400, "Одно из значений не подходит — проверьте поля и сохраните снова", "invalid")),
    ((asyncpg.ForeignKeyViolationError,),
     Reason(409, "Связанная запись уже удалена — обновите экран", "gone")),
    ((asyncpg.InvalidTextRepresentationError, asyncpg.DatetimeFieldOverflowError),
     Reason(400, "Значение в неверном формате — проверьте поля и сохраните снова", "invalid")),
    ((asyncio.TimeoutError, asyncpg.QueryCanceledError, asyncpg.TooManyConnectionsError,
      asyncpg.ConnectionDoesNotExistError, asyncpg.InterfaceError, ConnectionError),
     Reason(503, "База данных не ответила вовремя — изменения не сохранены, "
                 "повторите через минуту", "db_unavailable")),
)


def classify(exc: BaseException) -> Reason:
    """Причина по типу исключения; неизвестное — общая фраза, 500."""
    for types, reason in _BY_TYPE:
        if isinstance(exc, types):
            return reason
    return Reason(500, GENERIC, "error")


def response(exc: BaseException):
    """Ответ мини-аппа с причиной и кодом: {"error": ..., "code": ...}."""
    from services.mini_app_api import _json_resp
    r = classify(exc)
    return _json_resp({"error": r.message, "code": r.code}, r.status)
