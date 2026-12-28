"""Темы уведомлений из Telegram (services/notify_topics.py).

В группе: `/topics` или переход по ссылке «добавить бота» (startgroup=topics)
делает эту группу местом тем владельца-администратора и сразу создаёт темы
видов. В личке: `/topics` показывает, где сейчас темы и как их включить.
"""
from __future__ import annotations

import logging

import asyncpg
from aiogram import Bot, F, Router
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import Message

from services import notify_topics

router = Router()
log = logging.getLogger(__name__)
_GROUPS = {"group", "supergroup"}


async def _bind_here(message: Message, bot: Bot, pool: asyncpg.Pool) -> None:
    if message.from_user is None or message.from_user.is_bot:
        return
    try:
        ok, text = await notify_topics.bind_group(
            pool, bot, message.from_user.id, message.chat.id, message.chat.title or "")
    except Exception:
        log.exception("notify_topics_setup: bind chat=%s", message.chat.id)
        ok, text = False, "Не удалось подключить темы. Попробуйте ещё раз через минуту."
    try:
        await message.answer(text, parse_mode="HTML")
    except Exception:
        log.debug("notify_topics_setup: ответ в группу не ушёл", exc_info=True)


@router.message(CommandStart(deep_link=True, magic=F.args == "topics"), F.chat.type.in_(_GROUPS))
async def start_topics_in_group(message: Message, bot: Bot, pool: asyncpg.Pool) -> None:
    await _bind_here(message, bot, pool)


@router.message(Command("topics"), F.chat.type.in_(_GROUPS))
async def cmd_topics_in_group(message: Message, bot: Bot, pool: asyncpg.Pool) -> None:
    await _bind_here(message, bot, pool)


@router.message(Command("topics"), F.chat.type == "private")
async def cmd_topics_private(message: Message, command: CommandObject, pool: asyncpg.Pool) -> None:
    try:
        text = await notify_topics.status_text(pool, message.from_user.id)
    except Exception:
        log.exception("notify_topics_setup: status owner=%s", message.from_user.id)
        text = "Не удалось прочитать настройки тем. Попробуйте ещё раз через минуту."
    await message.answer(text, parse_mode="HTML")
