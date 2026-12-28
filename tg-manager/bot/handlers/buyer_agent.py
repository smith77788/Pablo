"""Личный закупщик покупателя: /buy — обход опубликованных витрин.

Обход и выбор — services/buyer_agent.
"""
from __future__ import annotations

import logging

from aiogram import F, Router
from aiogram.filters import Command, CommandStart
from aiogram.types import Message

from bot.utils.op_helpers import terminal_kb
from services import buyer_agent as ba

log = logging.getLogger(__name__)
router = Router(name="buyer_agent")


@router.message(Command("buy"), F.chat.type == "private")
async def cmd_buy(message: Message, pool=None, command=None) -> None:
    if pool is None:
        await message.answer("Витрины сейчас недоступны. Попробуйте позже.",
                             reply_markup=terminal_kb())
        return
    want = str(getattr(command, "args", "") or "")
    try:
        found = await ba.shop_around(pool, want)
    except Exception:
        log.warning("buyer_agent: обход не получился", exc_info=True)
        await message.answer("Обход витрин сейчас не получился. Попробуйте позже.",
                             reply_markup=terminal_kb())
        return
    await message.answer(ba.report_text(want, found), parse_mode="HTML",
                         reply_markup=terminal_kb(), disable_web_page_preview=True)


@router.message(CommandStart(deep_link=True, magic=F.args == "buy"),
                F.chat.type == "private")
async def start_buy(message: Message, pool=None) -> None:
    await cmd_buy(message, pool)
