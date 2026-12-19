"""Hermes Relay inbox handler — manage relay, route operator replies back to users."""

import logging
from aiogram import Router, F
from aiogram.types import CallbackQuery, Message
import aiohttp
import asyncpg
from bot.callbacks import RelayCb, BmCb
from bot.keyboards import relay_menu, relay_session_view, subscription_locked_markup
from bot.utils.subscription import require_plan, locked_text
from database import db
from database.db import fetchrow_bot
from services import bot_api
from bot.utils.op_helpers import safe_answer

log = logging.getLogger(__name__)

router = Router()


async def _relay_menu_text(row: asyncpg.Record, sessions: list) -> tuple[str, object]:
    label = f"@{row['username']}" if row["username"] else row["first_name"]
    relay_on = row.get("relay_enabled", False)
    status = "🟢 Включено" if relay_on else "🔴 Выключено"
    text = (
        f"📨 <b>Диалоги — {label}</b>\n\n"
        "📌 <b>Что это?</b>\n"
        "Живой чат через бота. Когда пользователь пишет вашему боту, сообщение пересылается вам сюда. Вы отвечаете — ответ уходит пользователю от имени бота.\n\n"
        "💡 <b>Как пользоваться:</b>\n"
        "Включите → пользователи пишут боту → вы получаете их сообщения → отвечайте «ответом на сообщение» прямо здесь.\n\n"
        f"Статус: {status}\n"
        f"Открытых диалогов: <b>{len(sessions)}</b>"
    )
    return text, relay_menu(row["bot_id"], relay_on, sessions)


@router.callback_query(RelayCb.filter(F.action == "menu"))
async def cb_relay_menu(
    callback: CallbackQuery, callback_data: RelayCb, pool: asyncpg.Pool
) -> None:
    if not await require_plan(pool, callback.from_user.id, "starter"):
        await safe_answer(callback)
        await callback.message.edit_text(
            locked_text("Диалоги", "starter"),
            parse_mode="HTML",
            reply_markup=subscription_locked_markup("starter", back_callback=BmCb(action="comms")),
        )
        return
    row = await db.get_bot(pool, callback_data.bot_id, callback.from_user.id)
    if not row:
        await callback.answer("Бот не найден.", show_alert=True)
        return
    await safe_answer(callback)
    sessions = await db.get_relay_sessions(pool, callback_data.bot_id)
    text, markup = await _relay_menu_text(row, sessions)
    await callback.message.edit_text(text, parse_mode="HTML", reply_markup=markup)


@router.callback_query(RelayCb.filter(F.action == "toggle"))
async def cb_relay_toggle(
    callback: CallbackQuery, callback_data: RelayCb, pool: asyncpg.Pool
) -> None:
    if not await require_plan(pool, callback.from_user.id, "starter"):
        await safe_answer(callback)
        await callback.message.edit_text(
            locked_text("Диалоги", "starter"),
            parse_mode="HTML",
            reply_markup=subscription_locked_markup("starter", back_callback=BmCb(action="comms")),
        )
        return
    row = await db.get_bot(pool, callback_data.bot_id, callback.from_user.id)
    if not row:
        await callback.answer("Бот не найден.", show_alert=True)
        return
    new_state = not row.get("relay_enabled", False)
    await db.enable_relay(
        pool, callback_data.bot_id, new_state, added_by=callback.from_user.id
    )
    status = "включены ✅" if new_state else "отключены ❌"
    await callback.answer(f"Диалоги {status}")
    # Reload row with updated state
    row2 = await db.get_bot(pool, callback_data.bot_id, callback.from_user.id)
    sessions = await db.get_relay_sessions(pool, callback_data.bot_id)
    text, markup = await _relay_menu_text(row2, sessions)
    await callback.message.edit_text(text, parse_mode="HTML", reply_markup=markup)


# ── Operator reply detection — route back to user ─────────────────────────


@router.message(F.reply_to_message & F.text)
async def handle_operator_reply(
    message: Message, pool: asyncpg.Pool, http: aiohttp.ClientSession
) -> None:
    """When operator replies to a forwarded relay message, send reply to original user."""
    reply_msg_id = message.reply_to_message.message_id
    session = await db.find_session_by_forwarded_msg(
        pool, reply_msg_id, message.from_user.id)
    if not session:
        return  # Not a relay reply — ignore

    # Сверка до отправки (services/crm_presend): «есть 5 шт.» при остатке 2,
    # новый срок при просроченном обещании. Без замечаний — сразу, как раньше.
    from services import crm_presend
    warnings = await crm_presend.check(pool, message.from_user.id, session["user_id"],
                                       message.text)
    if warnings:
        from bot.handlers.crm_presend import warning_markup
        await message.reply(crm_presend.warning_text(warnings), parse_mode="HTML",
                            reply_markup=warning_markup(reply_msg_id))
        return
    await deliver_operator_reply(message, pool, http, session, message.text)


async def deliver_operator_reply(message: Message, pool: asyncpg.Pool,
                                 http: aiohttp.ClientSession, session: dict,
                                 text: str) -> bool:
    """Отправить ответ человека клиенту и записать его в релей. True — доставлен."""
    ok, _ = await bot_api.send_message(
        http, session["token"], session["user_id"], text
    )
    if ok:
        try:
            sess_row = await pool.fetchrow(
                "SELECT id FROM relay_sessions WHERE bot_id=$1 AND user_id=$2",
                session["bot_id"],
                session["user_id"],
            )
        except Exception:
            log.warning("relay: sess_row fetchrow failed", exc_info=True)
            sess_row = None
        if sess_row:
            await db.save_relay_message(pool, sess_row["id"], "out", text)
        # Диалог бота-продавца: ответ человека забирает диалог у бота (бот не
        # говорит поверх человека) и ложится в его историю.
        from services import sales_desk
        await sales_desk.on_staff_reply(pool, session["bot_id"], session["user_id"], text,
                                        message.from_user.id)
        await message.reply("✅ Ответ доставлен пользователю.")
    else:
        await message.reply(
            "❌ Не удалось доставить ответ — пользователь мог заблокировать бота."
        )
    return bool(ok)


@router.callback_query(RelayCb.filter(F.action == "session"))
async def cb_relay_session(
    callback: CallbackQuery, callback_data: RelayCb, pool: asyncpg.Pool
) -> None:
    """View message history for a specific relay session."""
    session_id = callback_data.session_id
    # Get session info
    try:
        sess = await pool.fetchrow(
            """SELECT rs.*, mb.username as bot_username, mb.first_name as bot_name
               FROM relay_sessions rs
               JOIN managed_bots mb ON mb.bot_id=rs.bot_id
               WHERE rs.id=$1 AND mb.added_by=$2""",
            session_id,
            callback.from_user.id,
        )
    except Exception:
        log.warning("relay: cb_relay_session fetchrow failed", exc_info=True)
        sess = None
    if not sess:
        await callback.answer("Диалог не найден.", show_alert=True)
        return

    await safe_answer(callback)
    messages = await db.get_relay_session_messages(pool, session_id, limit=10)

    user_label = (
        f"@{sess['username']}"
        if sess.get("username")
        else (sess.get("first_name") or str(sess["user_id"]))
    )
    bot_label = (
        f"@{sess['bot_username']}"
        if sess.get("bot_username")
        else sess.get("bot_name", "бот")
    )

    if messages:
        history = []
        for msg in reversed(messages):  # chronological order
            arrow = "📩" if msg["direction"] == "in" else "📤"
            safe_msg = (
                msg["message_text"][:100]
                .replace("&", "&amp;")
                .replace("<", "&lt;")
                .replace(">", "&gt;")
            )
            history.append(f"{arrow} {safe_msg}")
        history_text = "\n".join(history)
    else:
        history_text = "(нет сообщений)"

    safe_user = (
        user_label.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    )
    safe_bot = bot_label.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    text = (
        f"💬 <b>Диалог с {safe_user}</b>\n"
        f"Бот: {safe_bot}\n\n"
        f"<b>Последние сообщения:</b>\n{history_text}"
    )
    try:
        templates = await db.get_templates(pool, callback.from_user.id)
    except Exception:
        log.exception(
            "relay: failed to fetch templates for user %d", callback.from_user.id
        )
        templates = []
    await callback.message.edit_text(
        text,
        parse_mode="HTML",
        reply_markup=relay_session_view(callback_data.bot_id, session_id, templates),
    )


@router.callback_query(RelayCb.filter(F.action == "quick_reply"))
async def cb_relay_quick_reply(
    callback: CallbackQuery,
    callback_data: RelayCb,
    pool: asyncpg.Pool,
    http: aiohttp.ClientSession,
) -> None:
    """Send a template message to the user as operator quick reply."""
    template = await db.get_template(
        pool, callback_data.template_id, callback.from_user.id
    )
    if not template:
        await callback.answer("Шаблон не найден.", show_alert=True)
        return

    # Get session details
    try:
        sess = await fetchrow_bot(
            pool,
            """SELECT rs.*, mb.token
               FROM relay_sessions rs
               JOIN managed_bots mb ON mb.bot_id=rs.bot_id
               WHERE rs.id=$1 AND mb.added_by=$2""",
            callback_data.session_id,
            callback.from_user.id,
        )
    except Exception:
        log.warning("relay: send_template sess fetchrow failed", exc_info=True)
        sess = None
    if not sess:
        await callback.answer("Диалог не найден.", show_alert=True)
        return

    ok, _ = await bot_api.send_message(
        http, sess["token"], sess["user_id"], template["text"]
    )
    if ok:
        await db.save_relay_message(
            pool, callback_data.session_id, "out", template["text"]
        )
        await callback.answer(f"✅ «{template['name']}» отправлен!")
    else:
        await callback.answer(
            "❌ Не удалось отправить — пользователь мог заблокировать бота.",
            show_alert=True,
        )


@router.callback_query(RelayCb.filter(F.action == "close_session"))
async def cb_relay_close_session(
    callback: CallbackQuery, callback_data: RelayCb, pool: asyncpg.Pool
) -> None:
    """Delete a relay session (and its messages via CASCADE)."""
    # Verify ownership
    try:
        sess = await pool.fetchrow(
            """SELECT rs.id FROM relay_sessions rs
               JOIN managed_bots mb ON mb.bot_id=rs.bot_id
               WHERE rs.id=$1 AND mb.added_by=$2""",
            callback_data.session_id,
            callback.from_user.id,
        )
    except Exception:
        log.warning("relay: close_session sess fetchrow failed", exc_info=True)
        sess = None
    if not sess:
        await callback.answer("Диалог не найден.", show_alert=True)
        return

    await db.close_relay_session(pool, callback_data.session_id)
    await callback.answer("🗑 Диалог закрыт")

    # Reload inbox menu
    row = await db.get_bot(pool, callback_data.bot_id, callback.from_user.id)
    sessions = await db.get_relay_sessions(pool, callback_data.bot_id)
    text, markup = await _relay_menu_text(row, sessions)
    await callback.message.edit_text(text, parse_mode="HTML", reply_markup=markup)
