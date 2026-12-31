"""Три ответа под пальцем: нажатие отправляет готовый ответ клиенту.

Кнопки кладёт services/sales_desk.markup, текст собирает services/quick_replies
в момент нажатия: диалог мог измениться, и устаревшую цену отправлять нельзя.
"""
from __future__ import annotations

import logging

import aiohttp
from aiogram import F, Router
from aiogram.types import CallbackQuery

from services import quick_replies as qr

log = logging.getLogger(__name__)
router = Router(name="quick_replies")


async def _owner_for(pool, bot_id: int, actor_id: int):
    """Владелец точки, если нажал он сам или человек его команды."""
    from services import sales_team
    owner_id = await pool.fetchval(
        "SELECT added_by FROM managed_bots WHERE bot_id=$1", int(bot_id))
    if not owner_id:
        return None
    if int(owner_id) == int(actor_id):
        return int(owner_id)
    return int(owner_id) if await sales_team.role_of(pool, int(owner_id),
                                                     int(actor_id)) else None


@router.callback_query(F.data.startswith(qr.CB))
async def cb_quick(call: CallbackQuery, pool=None) -> None:
    parsed = qr.parse_cb(call.data or "")
    if not parsed or pool is None:
        await call.answer("Кнопка устарела", show_alert=False)
        return
    bot_id, chat_id, kind = parsed
    owner_id = await _owner_for(pool, bot_id, int(call.from_user.id))
    if owner_id is None:
        await call.answer("Это не ваша точка", show_alert=True)
        return
    async with aiohttp.ClientSession() as http:
        body = await qr.send(pool, http, bot_id=bot_id, chat_id=chat_id,
                             owner_id=owner_id, kind=kind)
    if body:
        await call.answer("Отправлено клиенту")
        try:
            await call.message.reply(f"📨 Отправлено: {body[:200]}")
        except Exception:
            log.debug("quick_replies: подтверждение не добавлено", exc_info=True)
    else:
        await call.answer("Этим сейчас не ответить: диалог изменился",
                          show_alert=True)
