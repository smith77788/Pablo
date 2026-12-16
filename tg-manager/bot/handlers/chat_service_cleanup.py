"""Команда очистки подтверждённых системных уведомлений в том же чате."""
from __future__ import annotations

import asyncio
import logging

import asyncpg
from aiogram import Bot, F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

from services import chat_guard as cg
from services import chat_service_cleanup as service_clean
from services.logger import log_exc_swallow

log = logging.getLogger(__name__)
_GROUP = {"group", "supergroup"}


async def handle_service_message(message, bot, pool, activate, newcomers, leave, remove):
    guard = await cg.is_guarded(pool, message.chat.id)
    if not guard:
        guard = await activate(bot, pool, message.chat)
        if not guard:
            return
    settings = guard["settings"]
    ct = message.content_type
    if ct in cg.JOIN_TYPES:
        await newcomers(message, bot, pool, settings)
    if ct in cg.LEAVE_TYPES:
        await leave(pool, guard, message)
    removed = cg.should_delete_service(ct, settings) and await remove(message)
    if not removed and (notice := service_clean.notice_from(message, message.chat.id)):
        try:
            await service_clean.remember(pool, message.chat.id, notice)
        except Exception:
            log_exc_swallow(log, "guard: service message index")


def register(router: Router) -> None:
    router.message.register(cmd_clean_service, Command("clean"), F.chat.type.in_(_GROUP))
    router.callback_query.register(cb_clean_service, F.data.startswith("guardsc:"))


async def _can_clean_service(bot: Bot, chat_id: int, chat_type: str, actor_id: int) -> bool:
    """Fresh Telegram permissions for both parties, no owner/cache shortcuts."""
    try:
        actor, bot_member = await asyncio.wait_for(asyncio.gather(
            bot.get_chat_member(chat_id, actor_id), bot.get_chat_member(chat_id, bot.id)
        ), timeout=5)
    except Exception:
        return False
    return (actor.status == "creator"
            or (actor.status == "administrator" and getattr(actor, "can_delete_messages", False))) and (
                bot_member.status == "administrator"
                and (chat_type == "group" or getattr(bot_member, "can_delete_messages", False)))


async def cmd_clean_service(message: Message, bot: Bot, pool: asyncpg.Pool) -> None:
    """Preview only native, known membership notices in this chat."""
    if (not message.from_user or message.from_user.is_bot or message.sender_chat is not None
            or not await _can_clean_service(bot, message.chat.id, message.chat.type, message.from_user.id)):
        await message.reply("Нужны права удаления сообщений у вас и у бота.")
        return
    if message.reply_to_message:
        one = service_clean.notice_from(message.reply_to_message, message.chat.id)
        if one is None:
            await message.reply("Ответьте на системное сообщение о входе или выходе моложе 48 часов.")
            return
        rows, more = (one,), False
    else:
        try:
            rows, more = await service_clean.candidates(pool, message.chat.id)
        except Exception:
            await message.reply("Не удалось прочитать список известных сообщений; ничего не удалено.")
            return
    if not rows:
        await message.reply("Нет известных уведомлений о входе и выходе за 48 часов. "
                            "Бот не читает историю. Можно ответить /clean на конкретное уведомление.")
        return
    token = service_clean.offer(message.chat.id, message.from_user.id, rows)
    buttons = InlineKeyboardBuilder()
    buttons.button(text="Удалить", callback_data=f"guardsc:yes:{token}")
    buttons.button(text="Отмена", callback_data=f"guardsc:no:{token}")
    buttons.adjust(2)
    tail = " Остальные можно проверить отдельной командой." if more else ""
    await message.reply(f"Удалить уведомления о входе и выходе: {len(rows)}? "
                        f"Обычные сообщения и журнал действий не затрагиваются.{tail}",
                        reply_markup=buttons.as_markup())


async def cb_clean_service(callback: CallbackQuery, bot: Bot, pool: asyncpg.Pool) -> None:
    msg = callback.message
    if not isinstance(msg, Message) or msg.chat.type not in _GROUP:
        await callback.answer("Предпросмотр недоступен.")
        return
    parts = (callback.data or "").split(":")
    if len(parts) != 3:
        await callback.answer("Предпросмотр недоступен.")
        return
    _, choice, token = parts
    if choice not in {"yes", "no"}:
        await callback.answer("Предпросмотр недоступен.")
        return
    preview = service_clean.take(token, msg.chat.id, callback.from_user.id)
    if preview is None:
        await callback.answer("Запустите /clean заново. Подтвердить может только автор команды.", show_alert=True)
        return
    if choice == "no":
        await callback.answer("Отменено.")
        await msg.edit_text("Очистка отменена.")
        return
    if not await _can_clean_service(bot, msg.chat.id, msg.chat.type, callback.from_user.id):
        await callback.answer("Права больше не подтверждаются. Ничего не удалено.", show_alert=True)
        return
    await callback.answer("Начинаю очистку…")
    done, unknown = await service_clean.apply(bot, pool, preview)
    suffix = f" Не подтверждено или пропущено: {unknown}." if unknown else ""
    await msg.edit_text(f"Удалено системных уведомлений: {done}.{suffix}")
