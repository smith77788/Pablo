"""Пост «Модератор активирован» в группе и его кнопки быстрых действий.

Бот стал админом группы → один оформленный пост в формате публикаций ИИ
(services/guard_welcome поверх services/community_post_format). Кнопки внутри
поста сразу переключают защиту чата; нажать их может только админ этого чата,
после нажатия пост перерисовывается. Бот уже был админом и поменялись лишь права —
пост не повторяется, а короткая заметка уходит, только если это меняет работу.

Вынесено из bot/handlers/chat_guard.py (монолит заморожен); панель /guard,
проверка админа и deeplink прав берутся оттуда.
"""
from __future__ import annotations

import contextlib
import html
import logging

import asyncpg
from aiogram import Bot, F, Router
from aiogram.types import CallbackQuery

from bot.callbacks import GuardCb
from bot.handlers.chat_guard import (_ADMIN_STATUSES, _WANT_RIGHTS, _is_chat_admin,
                                     _panel_kb, _panel_text)
from services import chat_guard as cg
from services import guard_welcome as gw
from services.logger import log_exc_swallow

log = logging.getLogger(__name__)
router = Router()


async def on_promoted(bot: Bot, chat, old, new, settings: dict) -> None:
    """Вызов из on_my_status, когда бот (снова) админ группы."""
    missing = gw.missing_rights(new)
    if getattr(old, "status", "") in _ADMIN_STATUSES:
        await _rights_changed_note(bot, chat.id, gw.missing_rights(old), missing)
    else:
        await _post_activation(bot, chat, settings, missing)


@contextlib.asynccontextmanager
async def _main_bot_tg(bot: Bot):
    """Обёртка Bot API токена основного бота (та же, что публикует посты ИИ).
    Тесты подменяют её заглушкой."""
    import aiohttp
    from services.community_builder import BotApiTelegram
    async with aiohttp.ClientSession() as session:
        yield BotApiTelegram(session, bot.token)


def _pack(chat_id: int) -> gw.PackFn:
    return lambda action, key: GuardCb(action=action, chat_id=chat_id, key=key).pack()


async def _rights_url(bot: Bot) -> str:
    """Deeplink «выдать боту права админа» с нужным набором прав."""
    try:
        me = await bot.get_me()
    except Exception:
        return ""
    return f"https://t.me/{me.username}?startgroup=guard&admin={_WANT_RIGHTS}" if me.username else ""


async def _activation_post(bot: Bot, chat, settings: dict, missing: list[str]):
    url = await _rights_url(bot) if missing else ""
    return gw.build_post(chat.title or "", settings, missing, pack=_pack(chat.id), rights_url=url)


async def _post_activation(bot: Bot, chat, settings: dict, missing: list[str]) -> None:
    """Один оформленный пост в чат при выдаче админки."""
    try:
        post = await _activation_post(bot, chat, settings, missing)
        async with _main_bot_tg(bot) as tg:
            await gw.send(tg, chat.id, post)
    except Exception:
        log_exc_swallow(log, "guard: activation message")


async def _rights_changed_note(bot: Bot, chat_id: int, before: list[str], after: list[str]) -> None:
    """Права бота поменялись, а он уже админ: пишем, только если это что-то меняет."""
    if before == after:
        return
    if after:
        text = ("⚠️ <b>Не хватает прав:</b> " + html.escape(", ".join(after)) + ". "
                "Без них часть защиты не сработает — выдайте их в настройках администраторов.")
    else:
        text = "✅ Права на месте — модерация работает полностью."
    try:
        await bot.send_message(chat_id, text, parse_mode="HTML")
    except Exception:
        log_exc_swallow(log, "guard: rights note")


async def _welcome_press_ok(callback: CallbackQuery, callback_data: GuardCb, bot: Bot,
                            pool: asyncpg.Pool) -> bool:
    """Кнопку поста жмёт админ этого же чата, а чат под охраной."""
    msg = callback.message
    chat_id = callback_data.chat_id
    if msg is None or getattr(getattr(msg, "chat", None), "id", None) != chat_id:
        await callback.answer("⚠️ Кнопка устарела.", show_alert=True)
        return False
    if not await _is_chat_admin(bot, chat_id, callback.from_user.id):
        await callback.answer("⛔️ Эти кнопки только для админов чата. "
                              "Попросите администратора включить нужную защиту.", show_alert=True)
        return False
    if not await cg.is_guarded(pool, chat_id):
        await callback.answer("⚠️ Модерация в этом чате не активна: выдайте боту права администратора.",
                              show_alert=True)
        return False
    return True


async def _bot_missing_rights(bot: Bot, chat_id: int) -> list[str]:
    try:
        me = await bot.get_chat_member(chat_id, bot.id)
    except Exception:
        return []
    return gw.missing_rights(me)


async def _redraw_activation(bot: Bot, callback: CallbackQuery, settings: dict,
                             missing: list[str]) -> None:
    """Перерисовать пост с новым состоянием кнопок."""
    msg = callback.message
    try:
        post = await _activation_post(bot, msg.chat, settings, missing)
        async with _main_bot_tg(bot) as tg:
            await gw.edit(tg, msg.chat.id, msg.message_id, post, rich=not getattr(msg, "text", None))
    except Exception:
        log_exc_swallow(log, "guard: activation redraw")


@router.callback_query(GuardCb.filter(F.action == "wset"))
async def cb_welcome_toggle(callback: CallbackQuery, callback_data: GuardCb, bot: Bot,
                            pool: asyncpg.Pool) -> None:
    """Кнопка-тумблер поста активации: сохранить настройку и перерисовать пост."""
    if not await _welcome_press_ok(callback, callback_data, bot, pool):
        return
    chat_id = callback_data.chat_id
    try:
        settings, on = await gw.apply_toggle(pool, chat_id, callback_data.key)
    except ValueError:
        await callback.answer("⚠️ Кнопка устарела. Откройте /guard.", show_alert=True)
        return
    missing = await _bot_missing_rights(bot, chat_id)
    await callback.answer(gw.toggle_toast(callback_data.key, on, missing))
    await _redraw_activation(bot, callback, settings, missing)


@router.callback_query(GuardCb.filter(F.action == "wrights"))
async def cb_welcome_rights(callback: CallbackQuery, callback_data: GuardCb, bot: Bot,
                            pool: asyncpg.Pool) -> None:
    """«Проверить права»: перечитать права бота и убрать предупреждение, если их выдали."""
    if not await _welcome_press_ok(callback, callback_data, bot, pool):
        return
    missing = await _bot_missing_rights(bot, callback_data.chat_id)
    guard = await cg.get_chat(pool, callback_data.chat_id)
    await callback.answer("✅ Все права на месте" if not missing
                          else "Пока не хватает: " + ", ".join(missing), show_alert=bool(missing))
    await _redraw_activation(bot, callback, guard["settings"] if guard else cg.DEFAULT_SETTINGS, missing)


@router.callback_query(GuardCb.filter(F.action == "wpanel"))
async def cb_welcome_panel(callback: CallbackQuery, callback_data: GuardCb, bot: Bot,
                           pool: asyncpg.Pool) -> None:
    """«Все настройки»: панель /guard ответом на пост — без набора команды."""
    if not await _welcome_press_ok(callback, callback_data, bot, pool):
        return
    guard = await cg.get_chat(pool, callback_data.chat_id)
    s = guard["settings"] if guard else cg.DEFAULT_SETTINGS
    await callback.answer()
    try:
        await bot.send_message(callback_data.chat_id, _panel_text(s), parse_mode="HTML",
                               reply_markup=_panel_kb(callback_data.chat_id, s),
                               reply_to_message_id=callback.message.message_id)
    except Exception:
        log_exc_swallow(log, "guard: panel from activation post")

