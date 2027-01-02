"""Срок у шага, который ждёт ввода: брошенный шаг не забирает чужие сообщения.

Шаги диалога хранятся в базе без срока (services/pg_fsm_storage). Человек нажал
«Хочу продавать», ничего не прислал и ушёл, а через неделю любое его сообщение,
даже ссылку на канал для разбора, бот считал прайсом для магазина и отвечал
«Нужна ссылка на канал или прайс» (владелец, 29.12.2026).

Шаг, который пользуется этим модулем, ставит отметку `mark` при вопросе, а его
обработчик ввода стоит под фильтром `fresh`. Ответ на свежий шаг идёт прямо в
шаг, устаревший шаг закрывается и сообщение разбирается как обычное.
"""
from __future__ import annotations

import time

STEP_TTL = 30 * 60
KEY = "step_at"


async def mark(state) -> None:
    """Шаг только что спросил: отсчёт срока заново."""
    await state.update_data(**{KEY: time.time()})


def is_fresh(data: dict, now: float | None = None) -> bool:
    """ЧИСТАЯ. Шаг без отметки (поставлен до этого модуля) считается устаревшим."""
    try:
        at = float((data or {}).get(KEY) or 0)
    except (TypeError, ValueError):
        return False
    return (now if now is not None else time.time()) - at < STEP_TTL


async def fresh(message, state) -> bool:
    """Фильтр aiogram: шаг ещё ждёт ответа."""
    return is_fresh(await state.get_data())


async def stale(message, state) -> bool:
    """Фильтр aiogram: шаг брошен, сообщение ему уже не ответ."""
    return not is_fresh(await state.get_data())
