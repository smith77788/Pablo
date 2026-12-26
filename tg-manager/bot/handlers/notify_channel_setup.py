"""Личный мастер выбора канала-приёмника, доступный без Mini App."""
from __future__ import annotations

import asyncio
import hashlib
import html
import logging
import re

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder
from services import bot_notify_routes as routes

from bot.callbacks import BmCb, NOTIFY_SETTINGS_ORIGIN
from bot.utils.op_helpers import safe_answer, terminal_kb
from bot.utils.owner_error import owner_error

router = Router()
log = logging.getLogger(__name__)
_PAGE = 12


class NotifyChannelSetup(StatesGroup):
    channel = State()
    scope = State()


def _private(message) -> bool:
    return bool(message and message.chat.type == "private")


def _route_action(action: str, *args, origin: int = 0) -> str:
    # The optional last field is presentation only. Old workers ignore it
    # while using the same action and resource argument on a rolling deploy.
    scope = ("s",) if origin == NOTIFY_SETTINGS_ORIGIN else ()
    return ":".join(("nroute", action, *(str(arg) for arg in args), *scope))


def _notifications_back(origin: int) -> BmCb:
    return BmCb(action="notifications", page=NOTIFY_SETTINGS_ORIGIN if origin == NOTIFY_SETTINGS_ORIGIN else 0)


def _cancel_keyboard(origin: int = 0):
    kb = InlineKeyboardBuilder()
    kb.button(text="✖️ Отмена", callback_data=_route_action("cancel", origin=origin))
    return kb.as_markup()


def channel_reference(message):
    origin = getattr(message, "forward_origin", None)
    chat = getattr(origin, "chat", None) or getattr(origin, "sender_chat", None)
    if chat is not None:
        return int(chat.id)
    text = (getattr(message, "text", None) or "").strip()
    if re.fullmatch(r"-\d{1,20}", text):
        return int(text)
    if re.fullmatch(r"@[A-Za-z0-9_]{1,64}", text):
        return text
    raise ValueError("Перешлите сообщение канала или отправьте его @имя либо ID вида -100…")


async def verify_destination(bot, reference, owner_id: int) -> tuple[int, str]:
    """Обе стороны должны иметь права сейчас; сбой проверки не разрешает запись."""
    chat = await asyncio.wait_for(bot.get_chat(reference), timeout=15)
    if chat.type not in ("channel", "supergroup"):
        raise ValueError("Выберите канал или супергруппу, а не личный чат")
    me = await asyncio.wait_for(bot.get_me(), timeout=15)
    member, actor = await asyncio.wait_for(asyncio.gather(
        bot.get_chat_member(chat.id, me.id), bot.get_chat_member(chat.id, owner_id)), timeout=15)
    if actor.status not in ("creator", "administrator"):
        raise ValueError("Настраивать этот канал может только его владелец или администратор")
    if member.status not in ("creator", "administrator"):
        raise ValueError("Добавьте этого бота администратором канала-приёмника")
    if chat.type == "channel" and member.status != "creator" and getattr(member, "can_post_messages", None) is not True:
        raise ValueError("Выдайте боту право «Публикация сообщений» в канале")
    return int(chat.id), str(chat.title or chat.id)


def _crm_button(kb, origin: int = 0):
    from bot.handlers.inline_workspace import app_button

    button = app_button("📇 Открыть CRM", "deals")
    if button is None:
        # Keep a real, owner-scoped native CRM entry when the Mini App URL is
        # not configured, rather than linking to an unusable or generic page.
        kb.button(text="📇 Открыть CRM", callback_data=_route_action("crm", origin=origin))
    else:
        kb.row(button)


async def show_destinations(message, pool, owner_id: int, *, origin: int = 0):
    if not _private(message):
        return
    kb = InlineKeyboardBuilder()
    lines = [
        "📡 <b>Канал новых пользователей</b>", "",
        "Канал-приёмник получает уведомления о событиях ваших ресурсов. "
        "Личные уведомления остаются запасным вариантом, если канал не примет сообщение.",
        "",
        "<b>CRM работает отдельно.</b> Канал не создаёт контакты в CRM: "
        "если у заявки есть кнопка «В CRM», добавьте её оттуда. "
        "Открыть CRM можно и без канала-приёмника.",
    ]
    try:
        items = await routes.list_routes(pool, owner_id)
    except Exception:
        log.exception("notify_channel_setup: list unavailable owner=%s", owner_id)
        lines.append("\nНе удалось проверить состояние канала-приёмника. Повторите /notifychannel.")
        items = None
    if items == []:
        lines.append("\nКанал-приёмник ещё не настроен.")
    if items:
        lines.append("\nМаршруты сохранены; это не подтверждение доставки.")
    for row in items or ():
        title = str(row.get("chat_title") or row.get("chat_id"))
        brief = title if len(title) <= 35 else title[:34] + "…"
        enabled = row.get("enabled", True)
        status = "Маршрут включён" if enabled else "Маршрут на паузе"
        issue = " · была ошибка" if row.get("last_error") else ""
        lines.append(f"\n{html.escape(brief)} · {status}{issue}")
        kb.button(text=f"🧪 Проверить: {title}"[:64], callback_data=_route_action("test", int(row["id"]), origin=origin))
    if items is not None:
        kb.button(text="➕ Указать канал", callback_data=_route_action("add", origin=origin))
    _crm_button(kb, origin)
    kb.button(text="◀️ Уведомления", callback_data=_notifications_back(origin))
    kb.adjust(1)
    await message.answer("\n".join(lines), parse_mode="HTML", reply_markup=kb.as_markup())


async def _save_once(pool, owner_id: int, route: dict, title: str):
    # Serialize creation per owner: concurrent taps must not duplicate delivery.
    lock_key = int.from_bytes(hashlib.blake2b(f"notify-channel:{owner_id}".encode(), digest_size=8).digest(), "big", signed=True)
    async with pool.acquire() as conn, conn.transaction():
        await conn.execute("SELECT pg_advisory_xact_lock($1::bigint)", lock_key)
        existing = await routes.list_routes(conn, owner_id)
        same = next((item for item in existing if int(item["chat_id"]) == route["chat_id"]
                     and item.get("bot_ids") == route["bot_ids"]), None)
        return await routes.save_route(conn, owner_id, route, title, route_id=int(same["id"]) if same else None)


@router.message(Command("notifychannel"))
async def cmd_notify_channel(message: Message, pool, state: FSMContext):
    if not _private(message):
        await message.answer("Настройте канал в личном чате с ботом: /notifychannel")
        return
    await state.clear()
    await show_destinations(message, pool, message.from_user.id)


@router.callback_query(BmCb.filter(F.action == "notify_destinations"))
async def cb_notify_destinations(callback: CallbackQuery, callback_data: BmCb, pool, state: FSMContext):
    await safe_answer(callback)
    if not _private(callback.message):
        return
    await state.clear()
    await show_destinations(callback.message, pool, callback.from_user.id, origin=callback_data.page)


async def _scope_keyboard(pool, owner_id: int, page: int = 0, *, origin: int = 0):
    rows = await pool.fetch(
        "SELECT bot_id, username, first_name FROM managed_bots WHERE added_by=$1 AND is_active "
        "AND deleted_at IS NULL ORDER BY bot_id LIMIT $2 OFFSET $3", owner_id, _PAGE + 1, page * _PAGE)
    kb = InlineKeyboardBuilder()
    kb.button(text="Все мои ресурсы, включая новые", callback_data=_route_action("all", origin=origin))
    for row in rows[:_PAGE]:
        title = ("@" + row["username"]) if row.get("username") else (row.get("first_name") or str(row["bot_id"]))
        kb.button(text=str(title)[:64], callback_data=_route_action("pick", int(row["bot_id"]), origin=origin))
    if page:
        kb.button(text="◀️ Назад", callback_data=_route_action("page", page - 1, origin=origin))
    if len(rows) > _PAGE:
        kb.button(text="Далее ▶️", callback_data=_route_action("page", page + 1, origin=origin))
    kb.button(text="✖️ Отмена", callback_data=_route_action("cancel", origin=origin))
    kb.adjust(1)
    return kb.as_markup()


@router.callback_query(F.data.startswith("nroute:"))
async def cb_notify_setup(callback: CallbackQuery, pool, state: FSMContext):
    if not _private(callback.message):
        await safe_answer(callback)
        return
    uid = callback.from_user.id
    parts = (callback.data or "").split(":")
    action = parts[1] if len(parts) > 1 else ""
    expected = 3 if action in ("test", "pick", "page", "here") else 2
    origin = NOTIFY_SETTINGS_ORIGIN if len(parts) == expected + 1 and parts[-1] == "s" else 0
    if action == "crm":
        # The callback can only be followed in private chat. CRM reads use
        # callback.from_user.id as the owner, not the destination/channel.
        from bot.handlers.crm import cb_crm_dashboard

        try:
            await cb_crm_dashboard(callback, pool)
        except Exception:
            log.exception("notify_channel_setup: CRM dashboard unavailable owner=%s", uid)
            # Тупик: экран без кнопок означает, что человек помнит только
            # /menu. Отказ должен возвращать туда, откуда пришёл.
            await callback.message.answer(
                "Не удалось открыть CRM. Откройте /notifychannel и повторите.",
                reply_markup=terminal_kb(back=_notifications_back(origin)))
        return
    await safe_answer(callback)
    if action == "cancel":
        await state.clear()
        await show_destinations(callback.message, pool, uid, origin=origin)
        return
    if action == "add":
        await state.clear()
        await state.set_state(NotifyChannelSetup.channel)
        if origin:
            await state.update_data(notify_origin=origin)
        await callback.message.answer(
            "Добавьте этого бота администратором канала-приёмника с правом публикации. "
            "Затем перешлите сюда сообщение канала или отправьте его @имя / ID -100…\n"
            "Вы тоже должны быть администратором этого канала.", reply_markup=_cancel_keyboard(origin))
        return
    try:
        if action == "here":
            # «Слать сюда уведомления» из лички о подключённом канале: канал
            # уже известен, шаг «перешлите сообщение канала» пропускаем.
            await state.clear()
            chat_id, title = await verify_destination(callback.bot, int(parts[2]), uid)
            await state.update_data(notify_chat_id=chat_id)
            await state.set_state(NotifyChannelSetup.scope)
            await callback.message.answer(
                f"Канал: {html.escape(title)}\nВыберите, о каких ресурсах получать события:",
                parse_mode="HTML", reply_markup=await _scope_keyboard(pool, uid, origin=origin))
            return
        if action == "test":
            route_id = int(parts[2])
            items = await routes.list_routes(pool, uid)
            row = next((r for r in items if int(r["id"]) == route_id), None)
            if not row:
                raise ValueError("Канал уведомлений не найден")
            chat_id, _ = await verify_destination(callback.bot, int(row["chat_id"]), uid)
            await asyncio.wait_for(callback.bot.send_message(chat_id, "🔔 Проверка канала уведомлений Infragram. Канал доступен."), timeout=15)
            await callback.message.answer(
                "✅ Проверочное сообщение отправлено в выбранный канал.",
                reply_markup=terminal_kb(back=_notifications_back(origin)))
            return
        if await state.get_state() != NotifyChannelSetup.scope.state:
            raise ValueError("Настройка устарела. Откройте /notifychannel заново.")
        if action == "page":
            page = int(parts[2])
            if not 0 <= page <= 1000:
                raise ValueError("Неверная страница")
            await callback.message.answer("Выберите ресурсы:", reply_markup=await _scope_keyboard(pool, uid, page, origin=origin))
            return
        if action not in ("all", "pick"):
            raise ValueError("Неизвестное действие")
        data = await state.get_data()
        chat_id, title = await verify_destination(callback.bot, int(data["notify_chat_id"]), uid)
        bot_ids = None
        resource_label = "Все ваши ресурсы, включая новые"
        if action == "pick":
            bot_id = int(parts[2])
            owned = await pool.fetchrow(
                "SELECT bot_id, username, first_name FROM managed_bots "
                "WHERE bot_id=$1 AND added_by=$2 AND is_active AND deleted_at IS NULL", bot_id, uid)
            if not owned:
                raise ValueError("Бот не найден или не принадлежит вам")
            bot_ids = [bot_id]
            resource_label = ("@" + owned["username"]) if owned.get("username") else str(owned.get("first_name") or bot_id)
        route, error = routes.normalize({"name": title, "chat_id": chat_id, "bot_ids": bot_ids,
                                         "events": list(routes.EVENTS), "mute_dm": False, "enabled": True})
        if error:
            raise ValueError(error)
        route_id = await _save_once(pool, uid, route, title)
        if not route_id:
            raise RuntimeError("save rejected")
        await state.clear()
        await callback.message.answer(
            f"✅ Канал уведомлений сохранён: <b>{html.escape(title)}</b>\n"
            f"Ресурсы: {html.escape(resource_label)}\n"
            "Личные уведомления не отключены. Настроить ещё: /notifychannel",
            parse_mode="HTML",
            reply_markup=terminal_kb(back=_notifications_back(origin)))
    except (ValueError, KeyError, IndexError) as exc:
        # Текст исключения — наружу только через дверь owner_error: она чистит
        # секреты и переводит английскую фразу, а KeyError/IndexError — это
        # вообще не сообщение владельцу, а устаревшее состояние мастера.
        await callback.message.answer(
            owner_error(exc) if isinstance(exc, ValueError)
            else "Настройка устарела. Повторите /notifychannel.",
            reply_markup=terminal_kb(back=_notifications_back(origin)))
    except Exception:
        log.exception("notify_channel_setup: action failed owner=%s action=%s", uid, action)
        await callback.message.answer(
            "Не удалось проверить права или сохранить настройку. "
            "Проверьте права бота и повторите /notifychannel.",
            reply_markup=terminal_kb(back=_notifications_back(origin)))


@router.message(NotifyChannelSetup.channel)
async def msg_notify_destination(message: Message, pool, state: FSMContext):
    if not _private(message):
        return
    origin = 0
    try:
        data = await state.get_data()
        if data.get("notify_origin") == NOTIFY_SETTINGS_ORIGIN:
            origin = NOTIFY_SETTINGS_ORIGIN
        chat_id, title = await verify_destination(message.bot, channel_reference(message), message.from_user.id)
        keyboard = await _scope_keyboard(pool, message.from_user.id, origin=origin)
        await state.update_data(notify_chat_id=chat_id)
        await state.set_state(NotifyChannelSetup.scope)
        await message.answer(f"Канал: {html.escape(title)}\nВыберите, о каких ресурсах получать события:",
                             parse_mode="HTML", reply_markup=keyboard)
    except ValueError as exc:
        await message.answer(owner_error(exc), reply_markup=_cancel_keyboard(origin))
    except Exception:
        log.exception("notify_channel_setup: destination check failed owner=%s", message.from_user.id)
        await message.answer("Не удалось проверить канал. Добавьте бота администратором и повторите ввод.", reply_markup=_cancel_keyboard(origin))
