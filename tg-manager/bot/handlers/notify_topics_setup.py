"""Темы уведомлений из Telegram (services/notify_topics.py).

В группе: `/topics` или переход по ссылке «добавить бота» (startgroup=topics)
делает эту группу местом тем владельца-администратора и сразу создаёт темы
видов. В личке: `/topics` показывает, где сейчас темы и как их включить.

Режим темы: кнопки под закреплённой подсказкой (ntm:…) и команды /loud,
/quiet, /batch внутри темы — со звуком, без звука, сводкой раз в час.
"""
from __future__ import annotations

import logging

import asyncpg
from aiogram import Bot, F, Router
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import CallbackQuery, Message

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


@router.callback_query(F.data.startswith(notify_topics.MODE_CB))
async def cb_topic_mode(callback: CallbackQuery, pool: asyncpg.Pool) -> None:
    parsed = notify_topics.parse_mode_callback(callback.data or "")
    msg = callback.message
    if parsed is None or msg is None:
        await callback.answer()
        return
    mode, thread_id = parsed
    try:
        ok, text = await notify_topics.change_mode_here(
            pool, callback.from_user.id, msg.chat.id, thread_id, mode)
    except Exception:
        log.exception("notify_topics_setup: режим темы owner=%s", callback.from_user.id)
        ok, text = False, "Не удалось сменить режим. Попробуйте ещё раз через минуту."
    await callback.answer(text[:190], show_alert=not ok)
    if ok:
        try:
            await msg.edit_reply_markup(reply_markup=notify_topics.mode_keyboard(thread_id, mode))
        except Exception:
            log.debug("notify_topics_setup: кнопки режима не обновлены", exc_info=True)


@router.message(Command("loud", "quiet", "batch"))
async def cmd_topic_mode(message: Message, command: CommandObject, pool: asyncpg.Pool) -> None:
    if message.from_user is None or message.from_user.is_bot:
        return
    # Номер темы; в обычном чате его нет. Чужая тема отсеется по ключу.
    try:
        _ok, text = await notify_topics.change_mode_here(
            pool, message.from_user.id, message.chat.id, message.message_thread_id,
            command.command.lower())
    except Exception:
        log.exception("notify_topics_setup: режим темы командой owner=%s", message.from_user.id)
        text = "Не удалось сменить режим. Попробуйте ещё раз через минуту."
    try:
        await message.answer(text)
    except Exception:
        log.debug("notify_topics_setup: ответ о режиме не ушёл", exc_info=True)
