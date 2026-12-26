"""Торговый квартал: /quarter — сосед с товаром, которого нет у вас.

Квартал, соседи и проверенность фактами — services/trade_quarter.
"""
from __future__ import annotations

import logging

from aiogram import F, Router
from aiogram.filters import Command, CommandStart
from aiogram.types import Message

from bot.utils.op_helpers import terminal_kb
from services import trade_quarter as tq

log = logging.getLogger(__name__)
router = Router(name="trade_quarter")

_LEAVE = ("выйти", "выход", "уйти", "off")


@router.message(Command("quarter"), F.chat.type == "private")
async def cmd_quarter(message: Message, pool=None, command=None) -> None:
    if pool is None:
        await message.answer("Сначала подключите менеджера продаж: /shop",
                            reply_markup=terminal_kb())
        return
    owner_id = int(message.from_user.id)
    said = " ".join(str(getattr(command, "args", "") or "").split())
    try:
        quarter = await tq.quarter_of(pool, owner_id)
        if said.lower() in _LEAVE:
            await tq.leave(pool, owner_id)
            await message.answer(tq.screen_text(""), parse_mode="HTML",
                                reply_markup=terminal_kb())
            return
        if not quarter:
            name = await tq.join(pool, owner_id, said) if said else ""
            if not name:
                await message.answer(tq.screen_text(""), parse_mode="HTML",
                                    reply_markup=terminal_kb())
                return
            await message.answer(tq.screen_text(name), parse_mode="HTML",
                                reply_markup=terminal_kb())
            return
        found = await tq.neighbours_with(pool, owner_id, said) if said else None
    except Exception:
        log.warning("trade_quarter: квартал не собрался", exc_info=True)
        await message.answer("Квартал сейчас не собрался. Попробуйте позже.",
                            reply_markup=terminal_kb())
        return
    await message.answer(tq.screen_text(quarter, found), parse_mode="HTML",
                        reply_markup=terminal_kb(), disable_web_page_preview=True)


@router.message(CommandStart(deep_link=True, magic=F.args == "quarter"),
                F.chat.type == "private")
async def start_quarter(message: Message, pool=None) -> None:
    await cmd_quarter(message, pool)
