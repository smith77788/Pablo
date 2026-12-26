"""Оплата авторам за продажу: /authors — кто из авторов принёс продажи.

Подсчёт и ставка — services/author_payouts.
"""
from __future__ import annotations

import logging

from aiogram import F, Router
from aiogram.filters import Command, CommandStart
from aiogram.types import Message

from bot.utils.op_helpers import terminal_kb
from services import author_payouts as ap

log = logging.getLogger(__name__)
router = Router(name="author_payouts")


@router.message(Command("authors"), F.chat.type == "private")
async def cmd_authors(message: Message, pool=None, command=None) -> None:
    if pool is None:
        await message.answer("Сначала подключите менеджера продаж: /shop",
                             reply_markup=terminal_kb())
        return
    owner_id = int(message.from_user.id)
    said = " ".join(str(getattr(command, "args", "") or "").split())
    try:
        if said:
            rate = await ap.set_rate(pool, owner_id, said)
            if rate is None:
                await message.answer(
                    "Ставку не разобрал. Напишите «10%» или «50 UAH» — придумывать "
                    "за вас я не буду.", reply_markup=terminal_kb())
                return
        else:
            rate = await ap.rate_of(pool, owner_id)
        authors = await ap.by_author(pool, owner_id)
    except Exception:
        log.warning("author_payouts: подсчёт не собрался", exc_info=True)
        await message.answer("Подсчёт сейчас не собрался. Попробуйте позже.",
                             reply_markup=terminal_kb())
        return
    await message.answer(ap.report_text(authors, rate), parse_mode="HTML",
                         reply_markup=terminal_kb())


@router.message(CommandStart(deep_link=True, magic=F.args == "authors"),
                F.chat.type == "private")
async def start_authors(message: Message, pool=None) -> None:
    await cmd_authors(message, pool)
