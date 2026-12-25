"""Тайные намерения в любом чате (services/sales_secret): карточка и личный экран.

Кнопка карточки открывает личный чат с ботом: ответ даётся только там. Решает
сервис, здесь — типы Telegram.
"""
from __future__ import annotations

import logging

import aiohttp
from aiogram import Bot, F, Router
from aiogram.filters import CommandObject, CommandStart
from aiogram.types import (
    CallbackQuery, ChosenInlineResult, InlineKeyboardMarkup, InlineQueryResultArticle, InputTextMessageContent,
    LinkPreviewOptions, Message,
)

from services import sales_secret as ss

router = Router(name="sales_secret")
log = logging.getLogger(__name__)


def _kb(rows: list) -> InlineKeyboardMarkup | None:
    return InlineKeyboardMarkup.model_validate({"inline_keyboard": ss.telegram_rows(rows)}) if rows else None


async def results(pool, uid: int, query: str) -> list[InlineQueryResultArticle] | None:
    """Строки меню или None: запрос не о тайных намерениях."""
    arts = await ss.articles(pool, uid, query)
    if arts is None:
        return None
    return [InlineQueryResultArticle(
        id=a["id"], title=a["title"], description=a["description"], reply_markup=_kb(a["buttons"]),
        input_message_content=InputTextMessageContent(
            message_text=a["text"], parse_mode="HTML", link_preview_options=LinkPreviewOptions(is_disabled=True)))
        for a in arts]


def hint(query: str) -> str:
    return (ss.parse(query) or {}).get("hint") or "Каждый отвечает боту лично"


@router.chosen_inline_result(F.result_id.startswith(ss.RESULT_PREFIX))
async def on_sent(chosen: ChosenInlineResult, pool=None) -> None:
    r = await ss.by_token(pool, chosen.result_id[len(ss.RESULT_PREFIX):]) if pool is not None else None
    if r:
        await ss.use(pool, r, chosen.inline_message_id)


@router.callback_query(F.data.startswith(ss.CARD_CALLBACK))
async def on_card(callback: CallbackQuery, bot: Bot, pool=None) -> None:
    r = await ss.by_token(pool, (callback.data or "")[len(ss.CARD_CALLBACK):]) if pool is not None else None
    if not r:
        await callback.answer("Этот круг уже закрыт", show_alert=True)
        return
    await ss.use(pool, r, callback.inline_message_id)
    me = await bot.me()
    # Telegram сам открывает личный чат с ботом: чужим глазам ответ не виден.
    await callback.answer(url=f"https://t.me/{me.username}?start={ss.START}{r['token']}")


@router.message(CommandStart(deep_link=True, magic=F.args.startswith(ss.START)))
async def on_start(message: Message, command: CommandObject, pool=None) -> None:
    if message.chat.type != "private" or pool is None:
        return
    r = await ss.by_token(pool, (command.args or "")[len(ss.START):])
    if not r:
        await message.answer("Этот круг уже закрыт.")
        return
    text, rows = await ss.screen(pool, r, message.from_user.id, message.from_user.first_name or "")
    await message.answer(text, parse_mode="HTML", reply_markup=_kb(rows))
    if r["kind"] == "match" and r["status"] == "open":
        await _refresh(pool, r["token"])


async def _refresh(pool, token: str) -> None:
    r = await ss.by_token(pool, token)
    if r:
        async with aiohttp.ClientSession() as http:
            await ss.refresh_cards(pool, http, r)


@router.callback_query(F.data.startswith(ss.CALLBACK_PREFIX))
async def on_press(callback: CallbackQuery, bot: Bot, pool=None) -> None:
    action, _, rest = (callback.data or "")[len(ss.CALLBACK_PREFIX):].partition(":")
    token, *args = rest.split(":")
    msg = callback.message
    if pool is None or msg is None or msg.chat.type != "private":
        await callback.answer()
        return
    uid = callback.from_user.id
    if action == "p" and args and args[0].isdigit():
        await callback.answer()
        await msg.edit_reply_markup(reply_markup=_kb(ss.wish_rows(token, int(args[0]))))
        return
    res = await ss.press(pool, token, uid, action, args)
    if not res or not res.get("round"):
        await callback.answer("Этот круг уже закрыт")
        return
    r = res["round"]
    if action == "c":
        done = await ss.finish(pool, r["id"]) if res.get("creator") else None
        await callback.answer("Итог готов" if done else "Итог — когда ответят хотя бы трое")
        if done:
            async with aiohttp.ClientSession() as http:
                await ss.announce(pool, http, done)
        return
    await callback.answer("Ответ принят" if action == "d" else None)
    text, rows = await ss.screen(pool, r, uid, callback.from_user.first_name or "")
    try:
        await msg.edit_text(text, parse_mode="HTML", reply_markup=_kb(rows))
    except Exception:
        log.debug("sales_secret: экран не изменился", exc_info=True)
    for m in res["matches"]:
        try:
            await bot.send_message(m["chat_id"], ss.match_text(m), parse_mode="HTML")
        except Exception:
            log.warning("sales_secret: совпадение не дошло", exc_info=True)
    if res["changed"]:
        await _refresh(pool, token)
