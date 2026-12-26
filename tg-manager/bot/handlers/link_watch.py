"""Сторож подключений: /links — все связи, от которых зависит ответ клиенту.

Состояние связей, их цена и настоящая проверка провайдера — services/link_watch.
"""
from __future__ import annotations

import logging

from aiogram import F, Router
from aiogram.filters import Command, CommandStart
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from bot.utils.op_helpers import terminal_kb
from services import link_watch as lw

log = logging.getLogger(__name__)
router = Router(name="link_watch")


def _kb(rows: list[dict]) -> InlineKeyboardMarkup:
    kb = [[InlineKeyboardButton(text=b["text"], callback_data=b["callback_data"])
           for b in line] for line in lw.buttons(rows)]
    base = terminal_kb()
    if getattr(base, "inline_keyboard", None):
        kb.extend(base.inline_keyboard)
    return InlineKeyboardMarkup(inline_keyboard=kb) if kb else base


@router.message(Command("links"), F.chat.type == "private")
async def cmd_links(message: Message, pool=None) -> None:
    if pool is None:
        await message.answer("Сначала подключите бота: /bots",
                             reply_markup=terminal_kb())
        return
    uid = int(message.from_user.id)
    try:
        rows = await lw.links(pool, uid)
    except Exception:
        log.warning("link_watch: связи не собрались", exc_info=True)
        await message.answer("Сторож подключений сейчас не собрался. "
                             "Попробуйте ещё раз позже.", reply_markup=terminal_kb())
        return
    await message.answer(lw.screen_text(rows), parse_mode="HTML",
                         reply_markup=_kb(rows))


@router.message(CommandStart(deep_link=True, magic=F.args == "links"),
                F.chat.type == "private")
async def start_links(message: Message, pool=None) -> None:
    await cmd_links(message, pool)


@router.callback_query(F.data.startswith(lw.CB))
async def cb_links(call: CallbackQuery, pool=None) -> None:
    action, ident = lw.parse_cb(call.data or "")
    if not action or pool is None:
        await call.answer("Кнопка устарела", show_alert=False)
        return
    if action == "token":
        await call.answer()
        await call.message.answer(
            "Новый токен бота берут в @BotFather и присылают в разделе ботов: "
            "/bots. Подписчики, воронки и история сохранятся.",
            reply_markup=terminal_kb())
        return
    if action == "accounts":
        await call.answer()
        await call.message.answer("Аккаунты и их карантин — /accounts.",
                                  reply_markup=terminal_kb())
        return
    await call.answer("Спрашиваю провайдера…")
    try:
        result = await lw.check_ai(pool, int(call.from_user.id), ident)
    except Exception:
        log.warning("link_watch: проверка ИИ не удалась", exc_info=True)
        await call.message.answer("Проверка не вышла: провайдер не ответил и "
                                  "причину не сказал.", reply_markup=terminal_kb())
        return
    await call.message.answer(lw.check_text(result), parse_mode="HTML",
                              reply_markup=terminal_kb())
