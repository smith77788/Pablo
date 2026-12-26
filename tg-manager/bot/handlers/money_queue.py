"""Самые дорогие минуты: /queue — очередь диалогов по сгорающим деньгам.

Экран только читает: ничего не отправляет клиентам и ничего не пишет в базу.
Расчёт — services/money_queue.
"""
from __future__ import annotations

import logging

from aiogram import F, Router
from aiogram.filters import Command, CommandStart
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, Message

from bot.utils.op_helpers import terminal_kb
from services import money_queue as mq

log = logging.getLogger(__name__)
router = Router(name="money_queue")

NO_SHOP = "Сначала подключите менеджера продаж: /shop"


def _kb(rows: list[dict]) -> InlineKeyboardMarkup:
    kb = [[InlineKeyboardButton(text=b["text"], url=b["url"]) for b in line]
          for line in mq.buttons(rows)]
    base = terminal_kb()
    if getattr(base, "inline_keyboard", None):
        kb.extend(base.inline_keyboard)
    return InlineKeyboardMarkup(inline_keyboard=kb) if kb else base


@router.message(Command("queue"), F.chat.type == "private")
async def cmd_queue(message: Message, pool=None) -> None:
    if pool is None:
        await message.answer(NO_SHOP, reply_markup=terminal_kb())
        return
    uid = int(message.from_user.id)
    has = await pool.fetchval(
        "SELECT 1 FROM bot_sales_personas WHERE owner_id=$1 LIMIT 1", uid)
    if not has:
        await message.answer(NO_SHOP, reply_markup=terminal_kb())
        return
    try:
        rows = await mq.queue(pool, uid)
    except Exception:
        log.warning("money_queue: очередь не собрана", exc_info=True)
        await message.answer("Очередь сейчас не собралась. Попробуйте ещё раз через минуту.",
                             reply_markup=terminal_kb())
        return
    await message.answer(mq.queue_text(rows), parse_mode="HTML", reply_markup=_kb(rows))


@router.message(CommandStart(deep_link=True, magic=F.args == "queue"), F.chat.type == "private")
async def start_queue(message: Message, pool=None) -> None:
    await cmd_queue(message, pool)
