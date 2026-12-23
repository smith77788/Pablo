"""Живой агент сообщества: ответы на вопросы в чате без команд.

Отдельный роутер с самым низким приоритетом: обычный текст (не команда) в
привязанной к Community Builder группе доходит сюда, когда его не взял ни один
командный обработчик. Это НАБЛЮДАТЕЛЬ, а не обработчик — в конце всегда
SkipHandler, поэтому сообщение идёт дальше по роутерам нетронутым (учёт
активности, нуджи, модерация).

Вся логика отбора, темпа и ответа — в `services/community_live`; здесь только
тонкая привязка к aiogram.
"""
from __future__ import annotations

import logging
from typing import Any

import asyncpg
from aiogram import Bot, F, Router
from aiogram.dispatcher.event.bases import SkipHandler
from aiogram.types import LinkPreviewOptions, Message

from bot.handlers.community_society import _community

log = logging.getLogger(__name__)
router = Router()

_GROUP = {"group", "supergroup"}
_BOT_ME: dict[str, Any] = {}


async def _bot_username(bot: Bot) -> str:
    if "u" not in _BOT_ME:
        try:
            me = await bot.get_me()
            _BOT_ME["u"] = me.username or ""
        except Exception:  # noqa: BLE001 — без имени упоминание не распознаём, реплай работает
            return _BOT_ME.get("u", "")
    return _BOT_ME["u"]


@router.message(F.chat.type.in_(_GROUP), F.text | F.caption)
async def live_answer(message: Message, bot: Bot, pool: asyncpg.Pool) -> None:
    text = message.text or message.caption or ""
    u = message.from_user
    if not text.startswith("/") and u and not u.is_bot:
        try:
            com = await _community(pool, message.chat.id)
            if com and (com.get("ai_settings") or {}).get("live_answers"):
                from services import community_live
                bu = await _bot_username(bot)
                reply_to_bot = bool(message.reply_to_message and message.reply_to_message.from_user
                                    and message.reply_to_message.from_user.is_bot and bu
                                    and message.reply_to_message.from_user.username == bu)
                res = await community_live.respond(
                    pool, com, text=text, chat_id=message.chat.id, user_id=u.id,
                    bot_username=bu, is_reply_to_bot=reply_to_bot, message_id=message.message_id)
                if res:
                    # Длинный ответ приходит несколькими сообщениями по порядку.
                    for part in res.get("parts") or [res["text"]]:
                        await message.reply(part, parse_mode=res.get("parse_mode"),
                                            link_preview_options=LinkPreviewOptions(is_disabled=True))
        except Exception:  # noqa: BLE001 — живой ответ не должен ронять обработку чата
            log.debug("community live answer failed", exc_info=True)
    raise SkipHandler
