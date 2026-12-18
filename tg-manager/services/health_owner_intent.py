"""Ограниченный повтор парковки проверки здоровья после таймаута БД.

Только идемпотентный UPDATE состояния: WHERE повторно проверяет running,
намерение владельца и область исполнителя; SKIP LOCKED сохраняется в SQL.
Здесь нет Telegram-действий, запуска операции или изменения её прогресса.
"""
from __future__ import annotations

import asyncio
import logging

log = logging.getLogger(__name__)
_ATTEMPT_TIMEOUT_S = 3.0
_RETRY_DELAY_S = 0.25


async def execute_parking(pool, query: str, *args) -> str:
    """Одна повторная попытка только после TimeoutError, затем ошибка наружу.

    Таймаут мог случиться при очистке кэша подготовленных запросов asyncpg,
    до самого UPDATE. Даже если первая запись успела завершиться, повтор
    безопасен: уже припаркованная либо завершённая операция не подходит
    предикату. Синтаксическая ошибка и отмена процесса повтор не получают.
    """
    for attempt in (1, 2):
        try:
            return await asyncio.wait_for(
                pool.execute(query, *args), timeout=_ATTEMPT_TIMEOUT_S)
        except TimeoutError:
            if attempt == 2:
                raise
            log.warning(
                "Парковка проверки здоровья: запрос не завершился за %.1f с; "
                "одна повторная проверка текущего состояния",
                _ATTEMPT_TIMEOUT_S)
            await asyncio.sleep(_RETRY_DELAY_S)
