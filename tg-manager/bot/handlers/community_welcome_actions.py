"""Кнопки-действия под приветствием сообщества (services/community_welcome).

Новичок жмёт «👤 Мой профиль», «🔎 Найти специалиста», «📣 Разместить
предложение», «🧠 Поиск по базе знаний» или «❓ Все команды» — и видит
всплывающую подсказку, которую видит только он: что написать в чат и, для
профиля, что уже заполнено. В чат ничего не отправляется, поэтому кнопки
можно жать сколько угодно без шума для остальных.
"""
from __future__ import annotations

import logging

import asyncpg
from aiogram import F, Router
from aiogram.types import CallbackQuery

from services import community_welcome as cw
from services.logger import log_exc_swallow

log = logging.getLogger(__name__)
router = Router()


@router.callback_query(F.data.startswith(cw.ACTION_PREFIX))
async def cb_welcome_action(callback: CallbackQuery, pool: asyncpg.Pool) -> None:
    from services import community_builder as cb

    key = (callback.data or "")[len(cw.ACTION_PREFIX):]
    chat = getattr(callback.message, "chat", None)
    com = None
    if key in cw.ACTIONS and chat is not None:
        try:
            com = await cb.community_by_chat(pool, int(chat.id))
        except Exception:
            log_exc_swallow(log, "community welcome: сообщество по чату")
    if not com:
        await callback.answer("Эта кнопка устарела.", show_alert=True)
        return
    profile, specialists = None, 0
    try:
        if key == "profile":
            row = await pool.fetchrow(
                "SELECT specialization, company, about FROM cb_members "
                "WHERE community_id=$1 AND tg_user_id=$2", com["id"], callback.from_user.id)
            profile = dict(row) if row else None
        elif key == "find":
            specialists = int(await pool.fetchval(
                "SELECT COUNT(*) FROM cb_members WHERE community_id=$1 "
                "AND COALESCE(specialization, '') <> ''", com["id"]) or 0)
    except Exception:
        # Подсказка без цифр лучше, чем ошибка на кнопке.
        log_exc_swallow(log, "community welcome: данные для подсказки")
    await callback.answer(cw.action_text(key, profile=profile, specialists=specialists),
                          show_alert=True)
