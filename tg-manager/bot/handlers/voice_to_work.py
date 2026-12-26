"""Голос клиента в работу: кнопки карточки с расшифровкой.

Карточку кладёт services/voice_to_work.handle. Черновик уходит клиенту только
после нажатия «Отправить черновик».
"""
from __future__ import annotations

import logging

import aiohttp
from aiogram import F, Router
from aiogram.types import CallbackQuery

from services import voice_to_work as vtw

log = logging.getLogger(__name__)
router = Router(name="voice_to_work")


@router.callback_query(F.data.startswith(vtw.CB))
async def cb_voice_draft(call: CallbackQuery, pool=None) -> None:
    parsed = vtw.parse_cb(call.data or "")
    if not parsed or pool is None:
        await call.answer("Кнопка устарела", show_alert=False)
        return
    action, bot_id, chat_id = parsed
    uid = int(call.from_user.id)
    owner_id = await _owner_for(pool, bot_id, uid)
    if owner_id is None:
        await call.answer("Это не ваш диалог", show_alert=True)
        return
    if action == "mine":
        await call.message.edit_text("✏️ Хорошо, ответ за вами: я ничего не отправлял.")
        await call.answer()
        return
    _said, draft = await vtw.draft_for(pool, bot_id, chat_id, owner_id)
    if not draft:
        await call.answer("Черновика больше нет: диалог изменился", show_alert=True)
        return
    async with aiohttp.ClientSession() as http:
        ok = await vtw.send_draft(pool, http, bot_id=bot_id, chat_id=chat_id,
                                  owner_id=owner_id, body=draft)
    if ok:
        await call.message.edit_text("📨 Черновик отправлен клиенту.")
        await call.answer()
    else:
        await call.answer("Не отправилось: проверьте, активна ли точка", show_alert=True)


async def _owner_for(pool, bot_id: int, actor_id: int):
    """Владелец точки, если кнопку нажал он сам или человек его команды."""
    from services import sales_team
    owner_id = await pool.fetchval(
        "SELECT added_by FROM managed_bots WHERE bot_id=$1", int(bot_id))
    if not owner_id:
        return None
    if int(owner_id) == int(actor_id):
        return int(owner_id)
    role = await sales_team.role_of(pool, int(owner_id), int(actor_id))
    return int(owner_id) if role else None
