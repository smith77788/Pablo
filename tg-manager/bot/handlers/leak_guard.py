"""Сторож от увода клиентов: /leaks — чужие контакты в ответах сотрудников.

Проверку ставит сам путь ответа (services/sales_desk.on_staff_reply); здесь
владелец читает сводку. Ничего не блокируется.
"""
from __future__ import annotations

import logging

from aiogram import F, Router
from aiogram.filters import Command, CommandStart
from aiogram.types import Message

from bot.utils.op_helpers import terminal_kb
from services import leak_guard as lg

log = logging.getLogger(__name__)
router = Router(name="leak_guard")


@router.message(Command("leaks"), F.chat.type == "private")
async def cmd_leaks(message: Message, pool=None) -> None:
    if pool is None:
        await message.answer("Сначала подключите менеджера продаж: /shop",
                             reply_markup=terminal_kb())
        return
    uid = int(message.from_user.id)
    try:
        rows = await lg.digest(pool, uid)
        names = await lg.names_of(pool, uid)
    except Exception:
        log.warning("leak_guard: сводка не собралась", exc_info=True)
        await message.answer("Сводка сейчас не собралась. Попробуйте ещё раз позже.",
                             reply_markup=terminal_kb())
        return
    await message.answer(lg.digest_text(rows, names), parse_mode="HTML",
                         reply_markup=terminal_kb())


@router.message(CommandStart(deep_link=True, magic=F.args == "leaks"),
                F.chat.type == "private")
async def start_leaks(message: Message, pool=None) -> None:
    await cmd_leaks(message, pool)
