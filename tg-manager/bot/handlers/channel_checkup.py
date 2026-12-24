"""Разбор канала по @имени — первая польза без номера, аккаунта и настройки.

Человек присылает имя открытого канала (или ссылку) обычным сообщением и сразу
получает разбор, следом три готовых поста. Кнопка «Веди канал сам» передаёт
канал виртуальному администратору. Логика — services/channel_checkup.py.
"""
from __future__ import annotations

import logging
import re

from aiogram import F, Router
from aiogram.filters import Command, CommandObject, CommandStart, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

from bot.callbacks import AccCb, CheckupCb
from bot.utils.op_helpers import terminal_kb
from bot.utils.owner_error import owner_error
from services import channel_checkup as cc

log = logging.getLogger(__name__)
router = Router()

# Только сообщение целиком из имени канала или ссылки на него: фраза с @именем
# внутри и ссылки-приглашения (t.me/+…, t.me/c/…) сюда не попадают.
CHANNEL_RE = re.compile(
    r"\s*(?:@[A-Za-z]\w{3,31}|(?:https?://)?(?:www\.)?(?:t|telegram)\.me/(?:s/)?"
    r"[A-Za-z]\w{3,31}(?:/\d+)?/?(?:\?[\w=&%-]*)?)\s*", re.ASCII)

_ASK = ("🔎 Пришлите @имя открытого канала или ссылку на него.\n\n"
        "Я прочитаю последние посты и покажу, что мешает каналу расти, а потом напишу "
        "три готовых поста в его стиле. Номер телефона и настройка не нужны.")


@router.message(CommandStart(deep_link=True, magic=F.args == "check"), F.chat.type == "private")
@router.message(Command("check"), F.chat.type == "private")
async def cmd_check(message: Message, command: CommandObject, state: FSMContext, pool) -> None:
    await state.clear()
    if command.command == "check" and command.args:
        await _run(message, message.from_user.id, command.args, pool)
        return
    await message.answer(_ASK, parse_mode=None, reply_markup=terminal_kb())


@router.message(CommandStart(deep_link=True, magic=F.args.startswith(cc.START_PREFIX)),
                F.chat.type == "private")
async def open_shared(message: Message, command: CommandObject, state: FSMContext, pool) -> None:
    """Ссылка «поделиться»: сначала сам разбор, потом предложение прислать свой канал."""
    from database import db
    from services import referral_guard

    uid = message.from_user.id
    if await pool.fetchval("SELECT 1 FROM blocked_users WHERE user_id=$1", uid):
        await message.answer("⛔️ Ваш аккаунт заблокирован. Обратитесь в поддержку.", reply_markup=terminal_kb())
        return
    await state.clear()
    checkup = await cc.shared(pool, command.args[len(cc.START_PREFIX):])
    try:
        created = await db.register_or_update_user(
            pool, uid, message.from_user.username, message.from_user.first_name or "")
        if created is True and checkup:
            await referral_guard.accept(pool, checkup["user_id"], uid, message.bot)
        if created is True:
            from bot.handlers.admin import notify_new_platform_user
            await notify_new_platform_user(message.bot, pool, uid, message.from_user.username,
                                           message.from_user.first_name or "")
    except Exception:
        # Учёт приглашения не должен закрыть человеку сам разбор.
        log.exception("channel_checkup: приход по ссылке не учтён")
    if checkup:
        await message.answer(cc.report_text(checkup["report"]), parse_mode="HTML",
                             disable_web_page_preview=True)
        await message.answer("Хотите такой же разбор своего канала и три готовых поста? "
                             "Пришлите его @имя прямо сюда.", parse_mode=None,
                             reply_markup=terminal_kb())
        return
    await message.answer("Этот разбор уже удалён.\n\n" + _ASK, parse_mode=None,
                         reply_markup=terminal_kb())


@router.message(StateFilter(None), F.chat.type == "private", F.text.regexp(CHANNEL_RE, mode="fullmatch"))
async def got_channel(message: Message, pool) -> None:
    await _run(message, message.from_user.id, message.text, pool)


async def _run(message: Message, user_id: int, raw: str, pool) -> None:
    wait = await message.answer("🔎 Читаю последние посты канала…", parse_mode=None)
    try:
        checkup = await cc.make(pool, user_id, raw)
    except cc.CheckupError as exc:
        await wait.edit_text(owner_error(exc, html_escape=False), parse_mode=None,
                              reply_markup=terminal_kb())
        return
    except Exception:
        log.exception("channel_checkup: разбор не удался")
        await wait.edit_text("Разбор сейчас не получился. Пришлите имя канала ещё раз через минуту.",
                             parse_mode=None, reply_markup=terminal_kb())
        return
    await wait.edit_text(cc.report_text(checkup["report"]), parse_mode="HTML",
                         disable_web_page_preview=True,
                         reply_markup=await cc.report_markup(message.bot, checkup))
    writing = None
    if checkup["posts_status"] == "pending":
        writing = await message.answer("✍️ Пишу три поста в стиле канала, это займёт около минуты…",
                                       parse_mode=None)
    try:
        status, texts = await cc.posts(pool, checkup)
    except Exception:
        # Разбор сохранён: посты допишет фоновый шаг (channel_checkup.tick).
        log.exception("channel_checkup: посты не написаны, разбор %s", checkup["id"])
        status, texts = "pending", []
    if writing is not None:
        try:
            await writing.delete()
        except Exception:
            log.debug("channel_checkup: строка ожидания не удалена", exc_info=True)
    await cc.send_posts(message.bot, checkup, status, texts)


@router.callback_query(CheckupCb.filter(F.action == "ask"))
async def cb_ask(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await callback.answer()
    await callback.message.answer(_ASK, parse_mode=None, reply_markup=terminal_kb())


@router.callback_query(CheckupCb.filter(F.action == "admin"))
async def cb_admin(callback: CallbackQuery, callback_data: CheckupCb, pool) -> None:
    from services.channel_admin import ChannelAdminError

    checkup = await cc.get(pool, callback_data.id, callback.from_user.id)
    if not checkup:
        await callback.answer("Этот разбор уже удалён. Пришлите @имя канала ещё раз", show_alert=True)
        return
    await callback.answer()
    try:
        state, _ = await cc.want_admin(pool, checkup)
    except ChannelAdminError as exc:
        await callback.message.answer(owner_error(exc, html_escape=False), parse_mode=None,
                              reply_markup=terminal_kb())
        return
    if state == "working":
        await callback.message.answer(cc.working_text(checkup), parse_mode="HTML")
    elif state == "searching":
        await callback.message.answer(
            f"Ищу @{checkup['username']} среди каналов ваших аккаунтов. Как найду, сразу начну "
            "вести и напишу сюда. Больше ничего нажимать не нужно.", parse_mode=None)
    else:
        kb = InlineKeyboardBuilder()
        kb.button(text="📱 Подключить аккаунт", callback_data=AccCb(action="add"))
        await callback.message.answer(
            f"Чтобы публиковать в @{checkup['username']}, нужен аккаунт Telegram, который управляет "
            "этим каналом. Подключите его один раз: канал я найду сам и сразу начну вести.",
            parse_mode=None, reply_markup=kb.as_markup())
