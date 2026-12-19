"""Утренний план CRM: кнопка «Не присылать план» в самом сообщении.

Отключить можно там же, где план мешает (services/crm_morning_plan). Вернуть —
кнопкой в ответе. Отдельный модуль: bot/handlers/crm.py заморожен по размеру.
"""
import logging

import asyncpg
from aiogram import F, Router
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup

from bot.utils.op_helpers import safe_answer

router = Router()
log = logging.getLogger(__name__)


@router.callback_query(F.data.in_({"crmplan:off", "crmplan:on"}))
async def crm_morning_plan_toggle(callback: CallbackQuery, pool: asyncpg.Pool) -> None:
    from services.crm_morning_plan import set_enabled

    on = callback.data == "crmplan:on"
    try:
        await set_enabled(pool, callback.from_user.id, on)
    except Exception:
        log.exception("crm_morning_plan_toggle uid=%s", callback.from_user.id)
        await safe_answer(callback, "⚠️ Не получилось, попробуйте ещё раз", show_alert=True)
        return
    await safe_answer(callback, "План снова будет приходить" if on else "План больше не придёт")
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(
        text="Не присылать план" if on else "Присылать план снова",
        callback_data="crmplan:off" if on else "crmplan:on")]])
    try:
        await callback.message.edit_reply_markup(reply_markup=kb)
    except Exception:
        pass


@router.callback_query(F.data.in_({"crmplan:nudgeoff", "crmplan:nudgeon"}))
async def crm_reply_nudge_toggle(callback: CallbackQuery, pool: asyncpg.Pool) -> None:
    """«Не напоминать» под напоминанием о ждущих клиентах (services/crm_reply_timer)."""
    from services.crm_reply_timer import set_enabled

    on = callback.data == "crmplan:nudgeon"
    try:
        await set_enabled(pool, callback.from_user.id, on)
    except Exception:
        log.exception("crm_reply_nudge_toggle uid=%s", callback.from_user.id)
        await safe_answer(callback, "⚠️ Не получилось, попробуйте ещё раз", show_alert=True)
        return
    await safe_answer(callback, "Снова буду напоминать" if on else "Больше не напомню. Включить — в настройках CRM")
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(
        text="Не напоминать" if on else "Напоминать снова",
        callback_data="crmplan:nudgeoff" if on else "crmplan:nudgeon")]])
    try:
        await callback.message.edit_reply_markup(reply_markup=kb)
    except Exception:
        pass
