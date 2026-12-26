"""Цена ошибки ИИ: /aicost — что стоила бы каждая пойманная ошибка продавца.

Расчёт — services/ai_cost. Считаются только пойманные ошибки.
"""
from __future__ import annotations

import logging

from aiogram import F, Router
from aiogram.filters import Command, CommandStart
from aiogram.types import Message

from bot.utils.op_helpers import terminal_kb
from services import ai_cost as ac

log = logging.getLogger(__name__)
router = Router(name="ai_cost")


@router.message(Command("aicost"), F.chat.type == "private")
async def cmd_aicost(message: Message, pool=None) -> None:
    if pool is None:
        await message.answer("Сначала подключите менеджера продаж: /shop",
                             reply_markup=terminal_kb())
        return
    try:
        data = await ac.report(pool, int(message.from_user.id))
    except Exception:
        log.warning("ai_cost: сводка не собралась", exc_info=True)
        await message.answer("Сводка сейчас не собралась. Попробуйте позже.",
                             reply_markup=terminal_kb())
        return
    await message.answer(
        ac.screen_text(data["rows"], data["money"], data["stock"], data["days"]),
        parse_mode="HTML", reply_markup=terminal_kb())


@router.message(CommandStart(deep_link=True, magic=F.args == "aicost"),
                F.chat.type == "private")
async def start_aicost(message: Message, pool=None) -> None:
    await cmd_aicost(message, pool)
