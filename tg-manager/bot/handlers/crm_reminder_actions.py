"""Перенести или снять напоминание CRM прямо из его сообщения.

Напоминание («⏰ Напоминание по сделке: Поставка труб») приходило с одной
кнопкой — открыть мини-апп. Срок наступает один раз, и пролистанное сообщение
больше ни о чём не напомнит; чтобы перенести его на завтра, владелец должен был
открыть мини-апп и найти ту же строку руками. Теперь под напоминанием «⏰
Завтра», «⏰ Через неделю» и «✅ Снять».

Кнопка несёт только вид строки и её id: владелец проверяется запросом
(`owner_id = $2` в services/crm_reminder_actions), поэтому пересланное
сообщение чужими руками ничего не меняет. Результат дописывается строкой в
само напоминание, а кнопки убираются: повторное нажатие по уже снятому
напоминанию иначе отвечало бы отказом, будто что-то сломалось.
"""
from __future__ import annotations

import logging

import asyncpg
from aiogram import F, Router
from aiogram.types import CallbackQuery

from services import crm_reminder_actions as A
from services.logger import log_exc_swallow
from services.owner_time import when_y

log = logging.getLogger(__name__)
router = Router()

_GONE = "Напоминание уже снято или перенесено."
_BUSY = "⚠️ База недоступна, попробуйте ещё раз."
_MSG_LIMIT = 4096


async def _say(cb: CallbackQuery, line: str) -> None:
    """Дописать итог в само напоминание и убрать кнопки.

    Не вышло отредактировать (сообщение старое, удалено, текст слишком
    длинный) — владелец всё равно видит ответ всплывающей подсказкой: действие
    уже выполнено, и молчать о нём нельзя.
    """
    await cb.answer(line)
    msg = cb.message
    if msg is None:
        return
    text = (getattr(msg, "html_text", None) or getattr(msg, "text", "") or "")
    text = (text + "\n\n" + line)[:_MSG_LIMIT]
    try:
        await msg.edit_text(text, parse_mode="HTML", reply_markup=None)
    except Exception:
        log_exc_swallow(log, "crm_reminder_actions: отметка в напоминании")


@router.callback_query(F.data.startswith("crmrem:"))
async def on_reminder_action(cb: CallbackQuery, pool: asyncpg.Pool) -> None:
    parsed = A.parse(cb.data or "")
    if not parsed:
        await cb.answer(_GONE, show_alert=True)
        return
    kind, action, row_id, days = parsed
    owner_id = cb.from_user.id
    try:
        if action == "s":
            due = await A.snooze(pool, owner_id, kind, row_id, days)
            if due is None:
                await cb.answer(_GONE, show_alert=True)
                return
            await _say(cb, f"⏰ Перенесено на {when_y(due)}.")
            return
        if await A.clear(pool, owner_id, kind, row_id):
            await _say(cb, "✅ Напоминание снято.")
            return
        await cb.answer(_GONE, show_alert=True)
    except Exception:
        log.warning("crm_reminder_actions: действие %s не удалось", action, exc_info=True)
        await cb.answer(_BUSY, show_alert=True)
