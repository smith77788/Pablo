"""Причина отказа для владельца вместо общего «Повторите позже» (A6).

Мастера мини-аппа (менеджер продаж и другие) ловили любое исключение одной
веткой и отвечали «Внутренняя ошибка сервера. Повторите позже.» Человек не
понимал, что не так с его вводом, повторял то же самое и писал жалобу. Так было
с «О бизнесе» (#948). Большая часть таких исключений — не поломка сервера, а
понятный случай: такая запись уже есть, текст длиннее поля, число не влезает,
связанная запись уже удалена, база не ответила вовремя. Здесь они переводятся
в русскую фразу с кодом итога; подробности по-прежнему уходят в журнал.
Неизвестное остаётся общей фразой: выдумывать причину нельзя. Нарушение
CHECK или NOT NULL и неверный формат значения тоже остаются общими: их чаще
даёт служебная запись (журнал, аудит), а не поле владельца, и «проверьте
поля» отправило бы его искать ошибку там, где её нет.
"""
from __future__ import annotations

import asyncio
import errno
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
    ((asyncpg.ForeignKeyViolationError,),
     Reason(409, "Связанная запись уже удалена — обновите экран", "gone")),
    ((asyncpg.QueryCanceledError, asyncpg.TooManyConnectionsError,
      asyncpg.ConnectionDoesNotExistError, asyncpg.InterfaceError),
     Reason(503, "База данных не ответила вовремя — изменения не сохранены, "
                 "повторите через минуту", "db_unavailable")),
    # Повтор здесь действительно помогает: две записи столкнулись за одну
    # строку, и вторая попытка обычно проходит. Это ЕДИНСТВЕННЫЙ случай, где
    # «повторите» — правда, а не отговорка.
    ((asyncpg.DeadlockDetectedError, asyncpg.SerializationError),
     Reason(503, "Две записи столкнулись за одни и те же данные — повторите, "
                 "со второй попытки обычно проходит", "conflict_retry")),
    # Таймаут и обрыв соединения бывают и у базы, и у Telegram, и у прокси:
    # «база не ответила» на входе в аккаунт была бы неправдой.
    ((asyncio.TimeoutError, ConnectionError),
     Reason(503, "Сервис не ответил вовремя — повторите через минуту", "timeout")),
    # Доступ: это НЕ поломка, и «Повторите позже» звало повторять то, что
    # запрещено. Ни одного своего текста: фраза общая, потому что причина
    # запрета бывает разной (чужая запись, роль сотрудника, тариф).
    ((PermissionError,),
     Reason(403, "Нет доступа к этой записи", "forbidden")),
)


def _external_service_reason(exc: BaseException) -> Reason | None:
    """Внешний сервис не ответил — это не наша поломка.

    aiohttp импортируется лениво и проверяется по имени класса: тянуть его в
    модуль ради одной ветки незачем, а ловить голый OSError нельзя — под ним
    же лежит и «кончилось место».
    """
    for cls in type(exc).__mro__:
        if cls.__module__.startswith("aiohttp") and cls.__name__ == "ClientError":
            return Reason(503, "Внешний сервис не ответил — повторите через минуту",
                          "upstream")
    return None


def _no_space_reason(exc: BaseException) -> Reason | None:
    """Кончилось место на диске: повторять бессмысленно, пока не освободят.

    Общая фраза звала повторять ровно то, что гарантированно не выйдет.
    """
    if isinstance(exc, OSError) and getattr(exc, "errno", None) == errno.ENOSPC:
        return Reason(507, "На диске кончилось место — освободите его и повторите",
                      "no_space")
    return None


def classify(exc: BaseException) -> Reason:
    """Причина по типу исключения; неизвестное — общая фраза, 500.

    Порядок важен: «кончилось место» — это OSError, и ConnectionError тоже,
    поэтому частные случаи разбираются ДО общих веток таблицы.
    """
    special = _no_space_reason(exc) or _external_service_reason(exc)
    if special is not None:
        return special
    for types, reason in _BY_TYPE:
        if isinstance(exc, types):
            return reason
    return Reason(500, GENERIC, "error")


def response(exc: BaseException, fallback: str | None = None):
    """Ответ мини-аппа с причиной и кодом: {"error": ..., "code": ...}.

    fallback — фраза мастера для неизвестного исключения («Не удалось создать
    автоответ»): она точнее общей, но причины не выдумывает.
    """
    from services.mini_app_api import _json_resp
    r = classify(exc)
    msg = fallback if fallback and r.code == "error" else r.message
    return _json_resp({"error": msg, "code": r.code}, r.status)
