"""Разбор канала по @имени — первая польза без номера, аккаунта и настройки.

Человек нажимает «Разобрать мой канал» (или /check) и присылает имя открытого
канала — разбор, следом три готовых поста. То же имя, присланное без вопроса,
бот сам не разбирает: он спрашивает, что с каналом сделать (bot/handlers/inbox_choice),
и разбор — первый вариант. Кнопка «Веди канал сам» передаёт
канал виртуальному администратору. Логика — services/channel_checkup.py.
"""
from __future__ import annotations

import logging
import re

from aiogram import Bot, F, Router
from aiogram.dispatcher.event.bases import SkipHandler
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, ChatMemberUpdated, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

from bot.callbacks import AccCb, CheckupCb
from bot.utils import fresh_step
from bot.utils.op_helpers import cancel_kb, terminal_kb
from bot.utils.owner_error import owner_error
from services import channel_checkup as cc
from services import va_bot_door

log = logging.getLogger(__name__)
router = Router()

# Только сообщение целиком из имени канала или ссылки на него: фраза с @именем
# внутри и ссылки-приглашения (t.me/+…, t.me/c/…) сюда не попадают.
CHANNEL_RE = re.compile(
    r"\s*(?:@[A-Za-z]\w{3,31}|(?:https?://)?(?:www\.)?(?:t|telegram)\.me/(?:s/)?"
    r"[A-Za-z]\w{3,31}(?:/\d+)?/?(?:\?[\w=&%-]*)?)\s*", re.ASCII)

class CheckupFSM(StatesGroup):
    waiting = State()   # спросили @имя канала


async def ask(message: Message, state: FSMContext, text: str = "") -> None:
    """Спросить канал: следующее @имя идёт прямо в разбор."""
    await state.clear()
    await state.set_state(CheckupFSM.waiting)
    await fresh_step.mark(state)
    await message.answer(text or _ASK, parse_mode=None, reply_markup=cancel_kb())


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
    await ask(message, state)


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
        await ask(message, state, "Хотите такой же разбор своего канала и три готовых поста? "
                                  "Пришлите его @имя прямо сюда.")
        return
    await ask(message, state, "Этот разбор уже удалён.\n\n" + _ASK)


@router.message(CheckupFSM.waiting, F.chat.type == "private", F.text.regexp(CHANNEL_RE, mode="fullmatch"),
                fresh_step.fresh)
async def got_channel(message: Message, state: FSMContext, pool) -> None:
    await state.clear()
    await _run(message, message.from_user.id, message.text, pool)


@router.message(CheckupFSM.waiting, F.chat.type == "private", ~F.text.startswith("/"), fresh_step.fresh)
async def not_a_channel(message: Message) -> None:
    await message.answer("Нужно @имя открытого канала или ссылка на него, например @moy_kanal.",
                         parse_mode=None, reply_markup=cancel_kb())


@router.message(CheckupFSM.waiting, F.chat.type == "private", ~F.text.startswith("/"), fresh_step.stale)
async def on_stale_ask(message: Message, state: FSMContext) -> None:
    from bot.handlers import inbox_choice
    await inbox_choice.after_stale_step(message, state)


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
    await callback.answer()
    await ask(callback.message, state)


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
        me = await callback.bot.me()
        kb.button(text="➕ Добавить бота в канал", url=va_bot_door.add_url(me.username))
        kb.button(text="📱 Или подключить аккаунт", callback_data=AccCb(action="add"))
        kb.adjust(1)
        await callback.message.answer(
            f"Остался один шаг: добавьте меня администратором в @{checkup['username']}. Telegram сам "
            "предложит выбрать канал, номер телефона не нужен. Как добавите, сразу начну вести.",
            parse_mode=None, reply_markup=kb.as_markup())


@router.callback_query(CheckupCb.filter(F.action == "lead"))
async def cb_lead(callback: CallbackQuery, callback_data: CheckupCb, pool) -> None:
    """«Веди канал сам» у канала, куда только что добавили бота."""
    from services import channel_admin as ca

    uid = callback.from_user.id
    ch = await ca.channel_row(pool, uid, callback_data.id)
    if not ch:
        await callback.answer("Канал не найден. Добавьте бота в него ещё раз", show_alert=True)
        return
    await callback.answer()
    try:
        await va_bot_door.lead(pool, uid, callback_data.id)
    except ca.ChannelAdminError as exc:
        await callback.message.answer(owner_error(exc, html_escape=False), parse_mode=None,
                                      reply_markup=terminal_kb())
        return
    await callback.message.answer(cc.working_text({"report": {"title": ch["title"] or "канал"}}),
                                  parse_mode="HTML")


@router.callback_query(CheckupCb.filter(F.action == "scan"))
async def cb_scan(callback: CallbackQuery, callback_data: CheckupCb, pool) -> None:
    """«Разбор и 3 поста» у канала, куда только что добавили бота: тот же разбор,
    что по присланному @имени, без набора имени руками."""
    from services import channel_admin as ca

    uid = callback.from_user.id
    ch = await ca.channel_row(pool, uid, callback_data.id)
    if not ch or not ch.get("username"):
        await callback.answer("Разбор работает для открытых каналов с @именем. "
                              "Пришлите имя канала сюда, если оно есть.", show_alert=True)
        return
    await callback.answer()
    await _run(callback.message, uid, "@" + ch["username"], pool)


@router.my_chat_member(F.chat.type == "channel")
async def bot_in_channel(event: ChatMemberUpdated, bot: Bot, pool) -> None:
    """Бота добавили в канал или сняли. Без права публиковать — общий обработчик охраны."""
    from config import BOT_TOKEN
    from services import chat_guard

    # Публикует основной бот: права зеркала ему не помогут.
    if bot.id != int(BOT_TOKEN.split(":")[0]):
        raise SkipHandler
    new, chat, user = event.new_chat_member, event.chat, event.from_user
    status = getattr(new.status, "value", new.status)
    if status != "administrator" or not getattr(new, "can_post_messages", False) or user is None:
        await va_bot_door.disconnect(pool, chat.id)
        raise SkipHandler
    await chat_guard.register_chat(pool, user.id, chat.id, title=chat.title or "",
                                   username=chat.username or "")
    known = await va_bot_door.ready(pool, user.id, va_bot_door.channel_id_of(chat.id))
    channel_id = await va_bot_door.connect(pool, user.id, chat.id, chat.title or "", chat.username or "")
    if known:
        return      # поменяли другие права, рассказывать нечего
    checkup = await cc.waiting(pool, user.id, chat.username or "")
    from bot.handlers import chat_guard_activation as act
    from services import guard_welcome as gw
    try:
        if checkup and (await cc.want_admin(pool, checkup))[0] == "working":
            await bot.send_message(user.id, cc.working_text(checkup), parse_mode="HTML")
            return
        await bot.send_message(
            user.id, gw.channel_note(chat.title or "", can_post=True,
                                     can_invite=bool(getattr(new, "can_invite_users", False))),
            parse_mode=None, reply_markup=act.channel_actions(chat, channel_id))
    except Exception:
        # Человек мог не запускать бота: тогда писать ему нельзя, доступ всё равно
        # сохранён, а кнопки канала покажет его первый /start (announce_pending).
        log.info("channel_checkup: сообщение о канале %s не доставлено", channel_id, exc_info=True)
        return
    await va_bot_door.mark_announced(pool, user.id, channel_id)


async def announce_pending(message, pool) -> int:
    """/start: каналы, куда бота добавили до первого запуска, — с их кнопками.

    Без этого человек, добавивший бота в канал по ссылке «выбрать канал» раньше,
    чем нажал «Запустить», так и не узнавал, что канал подключён, и не видел
    «Веди канал сам» (прод 27.12.2026: «bot can't initiate conversation»)."""
    from types import SimpleNamespace

    from bot.handlers import chat_guard_activation as act
    from services import guard_welcome as gw

    uid = message.from_user.id
    sent = 0
    for ch in await va_bot_door.unannounced(pool, uid):
        chat = SimpleNamespace(id=va_bot_door.chat_id_of(ch["channel_id"]),
                               username=ch["username"] or None, title=ch["title"])
        # Про право приглашать здесь ничего не знаем — только первые два абзаца.
        note = "\n\n".join(gw.channel_note(ch["title"], can_post=True,
                                            can_invite=True).split("\n\n")[:2])
        await message.answer(note,
                             parse_mode=None,
                             reply_markup=act.channel_actions(chat, ch["channel_id"]))
        await va_bot_door.mark_announced(pool, uid, ch["channel_id"])
        sent += 1
    return sent
