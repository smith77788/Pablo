"""Нагрузка смены: /shift — сколько у кого диалогов и кого стоит разгрузить.

Экран только читает: ничего не переназначает (services/shift_load).
"""
from __future__ import annotations

import logging

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import Message

from bot.utils.op_helpers import terminal_kb
from services import shift_load as sl

log = logging.getLogger(__name__)
router = Router(name="shift_load")


@router.message(Command("shift"), F.chat.type == "private")
async def cmd_shift(message: Message, pool=None) -> None:
    if pool is None:
        await message.answer("Сначала подключите менеджера продаж: /shop",
                             reply_markup=terminal_kb())
        return
    uid = int(message.from_user.id)
    try:
        rows = await sl.rows(pool, uid)
    except Exception:
        log.warning("shift_load: нагрузка не собрана", exc_info=True)
        await message.answer("Нагрузка сейчас не собралась. Попробуйте ещё раз через минуту.",
                             reply_markup=terminal_kb())
        return
    names = await sl.names_of(pool, uid, [r["user_id"] for r in rows])
    await message.answer(sl.text(rows, names), parse_mode="HTML",
                         reply_markup=terminal_kb())
