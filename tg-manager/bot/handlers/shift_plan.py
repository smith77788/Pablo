"""Смена по прогнозу: /plan — расписание смен из прогноза диалогов.

Прогноз и измеренная нагрузка — services/shift_plan. Ничего не назначает само.
"""
from __future__ import annotations

import logging

from aiogram import F, Router
from aiogram.filters import Command, CommandStart
from aiogram.types import Message

from bot.utils.op_helpers import terminal_kb
from services import shift_plan as sp

log = logging.getLogger(__name__)
router = Router(name="shift_plan")


@router.message(Command("plan"), F.chat.type == "private")
async def cmd_plan(message: Message, pool=None) -> None:
    if pool is None:
        await message.answer("Сначала подключите менеджера продаж: /shop",
                             reply_markup=terminal_kb())
        return
    try:
        data = await sp.report(pool, int(message.from_user.id))
    except Exception:
        log.warning("shift_plan: расписание не собралось", exc_info=True)
        await message.answer("Расписание сейчас не собралось. Попробуйте позже.",
                             reply_markup=terminal_kb())
        return
    await message.answer(sp.digest_text(data), parse_mode="HTML",
                         reply_markup=terminal_kb())


@router.message(CommandStart(deep_link=True, magic=F.args == "plan"),
                F.chat.type == "private")
async def start_plan(message: Message, pool=None) -> None:
    await cmd_plan(message, pool)
