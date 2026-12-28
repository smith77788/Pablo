"""Журнал доступа к клиенту: /access — кто открывал карточки и переписки.

Записи ставят сами ручки, отдающие клиента (services/client_access_log);
здесь владелец их читает.
"""
from __future__ import annotations

import logging

from aiogram import F, Router
from aiogram.filters import Command, CommandStart
from aiogram.types import Message

from bot.utils.op_helpers import terminal_kb
from services import client_access_log as cal

log = logging.getLogger(__name__)
router = Router(name="client_access_log")


@router.message(Command("access"), F.chat.type == "private")
async def cmd_access(message: Message, pool=None) -> None:
    if pool is None:
        await message.answer("Сначала подключите менеджера продаж: /shop",
                             reply_markup=terminal_kb())
        return
    uid = int(message.from_user.id)
    try:
        rows = await cal.entries(pool, uid)
        stats = cal.by_actor(rows, uid)
        names = await cal.names_of(pool, uid)
    except Exception:
        log.warning("client_access_log: журнал не собрался", exc_info=True)
        await message.answer("Журнал сейчас не собрался. Попробуйте ещё раз позже.",
                             reply_markup=terminal_kb())
        return
    await message.answer(cal.screen_text(rows, stats, names, uid),
                         parse_mode="HTML", reply_markup=terminal_kb())


@router.message(CommandStart(deep_link=True, magic=F.args == "access"),
                F.chat.type == "private")
async def start_access(message: Message, pool=None) -> None:
    await cmd_access(message, pool)
