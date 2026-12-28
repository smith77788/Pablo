"""Карта потерь по часам: /hours — где неделя теряет заказы.

Расчёт по собственным числам бизнеса — services/hour_map.
"""
from __future__ import annotations

import logging

from aiogram import F, Router
from aiogram.filters import Command, CommandStart
from aiogram.types import Message

from bot.utils.op_helpers import terminal_kb
from services import hour_map as hm

log = logging.getLogger(__name__)
router = Router(name="hour_map")


@router.message(Command("hours"), F.chat.type == "private")
async def cmd_hours(message: Message, pool=None) -> None:
    if pool is None:
        await message.answer("Сначала подключите менеджера продаж: /shop",
                             reply_markup=terminal_kb())
        return
    try:
        data = await hm.report(pool, int(message.from_user.id))
    except Exception:
        log.warning("hour_map: карта не собралась", exc_info=True)
        await message.answer("Карта часов сейчас не собралась. Попробуйте позже.",
                             reply_markup=terminal_kb())
        return
    await message.answer(hm.digest_text(data), parse_mode="HTML",
                         reply_markup=terminal_kb())


@router.message(CommandStart(deep_link=True, magic=F.args == "hours"),
                F.chat.type == "private")
async def start_hours(message: Message, pool=None) -> None:
    await cmd_hours(message, pool)
