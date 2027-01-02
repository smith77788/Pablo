"""Лучшие ответы: /best — ответы, после которых клиенты покупали.

Пара попадает в образцы менеджера только нажатием владельца
(services/best_answers).
"""
from __future__ import annotations

import logging

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from bot.utils.op_helpers import terminal_kb
from services import best_answers as ba

log = logging.getLogger(__name__)
router = Router(name="best_answers")


@router.message(Command("best"), F.chat.type == "private")
async def cmd_best(message: Message, pool=None) -> None:
    if pool is None:
        await message.answer("Сначала подключите менеджера продаж: /shop",
                             reply_markup=terminal_kb())
        return
    uid = int(message.from_user.id)
    try:
        pairs = await ba.winning_pairs(pool, uid)
    except Exception:
        log.warning("best_answers: пары не собраны", exc_info=True)
        await message.answer("Лучшие ответы сейчас не собрались. Попробуйте ещё раз позже.",
                             reply_markup=terminal_kb())
        return
    kb = [[InlineKeyboardButton(text=b["text"], callback_data=b["callback_data"])
           for b in line] for line in ba.buttons(pairs)]
    base = terminal_kb()
    if getattr(base, "inline_keyboard", None):
        kb.extend(base.inline_keyboard)
    await message.answer(ba.screen_text(pairs), parse_mode="HTML",
                         reply_markup=InlineKeyboardMarkup(inline_keyboard=kb) if kb else base)


@router.callback_query(F.data.startswith(ba.CB))
async def cb_add(call: CallbackQuery, pool=None) -> None:
    dialog_id = ba.parse_cb(call.data or "")
    if dialog_id is None or pool is None:
        await call.answer("Кнопка устарела", show_alert=False)
        return
    pair = await ba.pair_of(pool, int(call.from_user.id), dialog_id)
    if not pair:
        await call.answer("Это не ваш диалог", show_alert=True)
        return
    if await ba.promote(pool, int(call.from_user.id), pair):
        await call.answer("Добавлено в образцы менеджера")
    else:
        await call.answer("Такой образец уже есть или пара не годится", show_alert=True)
