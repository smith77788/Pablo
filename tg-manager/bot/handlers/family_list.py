"""Общий список покупок семьи: /list, «+ молоко», вычеркнуть нажатием.

Бот ведёт в группе ОДНО сообщение-список и правит его на месте
(services/family_list). Новых сообщений в семейном чате от этого не прибавляется.
"""
from __future__ import annotations

import logging

import asyncpg
from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command
from aiogram.types import CallbackQuery, Message

from services import family_list as fl

log = logging.getLogger(__name__)
router = Router()


def _markup(items: list[dict]):
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
    rows = fl.keyboard(items)["inline_keyboard"]
    if not rows:
        return None
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=b["text"], url=b["url"]) if b.get("url")
         else InlineKeyboardButton(text=b["text"], callback_data=b["callback_data"])
         for b in row] for row in rows])


async def _show(message: Message, pool: asyncpg.Pool, lst: dict) -> None:
    items = await fl.items_of(pool, int(lst["id"]))
    sent = await message.answer(fl.render(lst.get("title"), items), parse_mode="HTML",
                                reply_markup=_markup(items))
    await fl.remember_message(pool, int(lst["id"]), int(sent.message_id))


async def _redraw(pool: asyncpg.Pool, message: Message, lst: dict) -> None:
    """Переписать сообщение-список на месте."""
    items = await fl.items_of(pool, int(lst["id"]))
    try:
        await message.edit_text(fl.render(lst.get("title"), items), parse_mode="HTML",
                                reply_markup=_markup(items))
    except TelegramBadRequest:
        # Тот же текст — Telegram отказывает редактировать, и это нормально.
        log.debug("family_list: список не изменился")
    except Exception:
        log.debug("family_list: список не перерисовался", exc_info=True)


@router.message(Command("list"))
async def cmd_list(message: Message, pool: asyncpg.Pool) -> None:
    lst = await fl.get_or_create(pool, message.chat.id, message.from_user.id)
    await _show(message, pool, lst)


@router.message(Command("add"))
async def cmd_add(message: Message, pool: asyncpg.Pool) -> None:
    await _append(message, pool, message.text or "")


@router.message(F.text.startswith("+"))
async def plus_item(message: Message, pool: asyncpg.Pool) -> None:
    await _append(message, pool, message.text or "")


async def _append(message: Message, pool: asyncpg.Pool, text: str) -> None:
    texts = fl.parse_add(text)
    if not texts:
        return
    lst = await fl.get_or_create(pool, message.chat.id, message.from_user.id)
    added = await fl.add_items(pool, int(lst["id"]), texts, message.from_user.id)
    if not added:
        await message.answer("Это уже есть в списке — смотрите /list")
        return
    await _show(message, pool, lst)


@router.callback_query(F.data.startswith(fl.CB))
async def on_tap(call: CallbackQuery, pool: asyncpg.Pool) -> None:
    lst = await fl.by_chat(pool, call.message.chat.id)
    if not lst:
        await call.answer("Списка здесь больше нет")
        return
    action, _, arg = (call.data or "")[len(fl.CB):].partition(":")
    if action == "done" and arg.isdecimal():
        await fl.mark_done(pool, int(lst["id"]), int(arg))
        await call.answer("Отметил")
    elif action == "clear":
        gone = await fl.clear_done(pool, int(lst["id"]))
        await call.answer(f"Убрал купленное: {gone}" if gone else "Купленного нет")
    else:
        await call.answer()
        return
    await _redraw(pool, call.message, lst)
