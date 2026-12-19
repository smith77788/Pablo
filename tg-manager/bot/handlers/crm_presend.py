"""Сверка ответа менеджера до отправки: кнопки под предупреждением.

Предупреждение (services/crm_presend) — ответ на сообщение менеджера; само
сообщение менеджера отвечает на пересланное сообщение клиента. В кнопке —
номер того пересланного сообщения: по нему, как и в релее, находится разговор
только среди ботов этого владельца. Текст берётся из сообщения менеджера,
на которое отвечает предупреждение, — ровно то, что он написал.
"""
import logging

import aiohttp
import asyncpg
from aiogram import F, Router
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup

from bot.utils.op_helpers import safe_answer
from database import db

router = Router()
log = logging.getLogger(__name__)


def warning_markup(forwarded_msg_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="Отправить как есть", callback_data=f"relaypre:s:{int(forwarded_msg_id)}"),
        InlineKeyboardButton(text="Не отправлять", callback_data="relaypre:x")]])


@router.callback_query(F.data.startswith("relaypre:"))
async def relay_presend(callback: CallbackQuery, pool: asyncpg.Pool,
                        http: aiohttp.ClientSession) -> None:
    from bot.handlers.relay import deliver_operator_reply

    msg = callback.message
    if callback.data == "relaypre:x":
        await safe_answer(callback, "Не отправлено")
        try:
            await msg.edit_text(msg.html_text + "\n\n<i>Не отправлено. Исправьте и ответьте снова.</i>",
                                parse_mode="HTML", reply_markup=None)
        except Exception:
            pass
        return
    try:
        fwd = int(callback.data.split(":")[2])
    except (IndexError, ValueError):
        await safe_answer(callback)
        return
    own = getattr(msg, "reply_to_message", None)
    text = getattr(own, "text", None) if own else None
    session = await db.find_session_by_forwarded_msg(pool, fwd, callback.from_user.id)
    if not (session and text):
        await safe_answer(callback, "Разговор не найден — ответьте клиенту снова", show_alert=True)
        return
    await safe_answer(callback)
    try:
        await msg.edit_reply_markup(reply_markup=None)
    except Exception:
        pass
    await deliver_operator_reply(own, pool, http, session, text)
