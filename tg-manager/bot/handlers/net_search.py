"""Покупки из любого чата: гостевые сообщения главного бота (services/net_search).

Человек в любом чате упоминает главного бота с запросом — бот отвечает в тот же
чат предложениями продавцов сети. Гостевой режим включается у бота в BotFather.
"""
from __future__ import annotations

import logging

import asyncpg
from aiogram import Router
from aiogram.types import (InlineKeyboardButton, InlineKeyboardMarkup,
                           InlineQueryResultArticle, InputTextMessageContent, Message)

from services import net_search as ns

log = logging.getLogger(__name__)
router = Router()


@router.guest_message()
async def guest_search(message: Message, pool: asyncpg.Pool) -> None:
    qid = getattr(message, "guest_query_id", None)
    if not qid:
        return
    me = await message.bot.get_me()
    # Город — отбор, а не прибавка к счёту: пуховик из другой страны
    # покупателю в Киеве не товар. Единая дверь поиска — ns.find.
    try:
        got = await ns.find(pool, message.text or message.caption or "")
    except Exception:
        log.warning("net_search: поиск не удался", exc_info=True)
        got = {"query": ns.parse(message.text or message.caption or ""),
               "items": [], "city": "", "elsewhere": False}
    query, items = got["query"], got["items"]
    if not items:
        # Незакрытый спрос — в карту сети (services/demand_map, изобретение №12).
        from services import demand_map
        await demand_map.record_miss(pool, query.get("words") or [],
                                     message.text or message.caption or "")
    text, rows = ns.render(query, items, me.username or "",
                           city=got.get("city") or "",
                           elsewhere=bool(got.get("elsewhere")))
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=b["text"], url=b["url"]) for b in row] for row in rows
    ]) if rows else None
    result = InlineQueryResultArticle(
        id="net", title="Infragram: предложения продавцов",
        input_message_content=InputTextMessageContent(message_text=text, parse_mode="HTML",
                                                      link_preview_options=None),
        reply_markup=kb)
    try:
        await message.bot.answer_guest_query(guest_query_id=qid, result=result)
    except Exception:
        log.warning("net_search: ответ в чат не ушёл", exc_info=True)
