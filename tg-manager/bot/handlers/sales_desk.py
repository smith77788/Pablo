"""Кнопки пульта продаж у уведомления о заявке бота-продавца.

Уведомление присылает services/sales_desk.py: заказ, просьба позвать человека
или сообщение клиента, пока диалог у человека. Ответ клиенту — «ответом на
сообщение» (bot/handlers/relay.py), а здесь две кнопки:

* «↩️ Вернуть боту» — продавец снова ведёт диалог сам;
* «🙋 Взять диалог» — бот замолкает, дальше отвечает человек.

Владелец проверяется запросом: кнопка несёт только id бота и клиента, а
чужой бот ничего не изменит.
"""
from __future__ import annotations

import logging

import asyncpg
from aiogram import F, Router
from aiogram.types import CallbackQuery

from bot.callbacks import SalesDeskCb
from bot.utils.op_helpers import safe_answer

log = logging.getLogger(__name__)
router = Router()


@router.callback_query(SalesDeskCb.filter(F.action == "ret"))
async def cb_return_to_bot(call: CallbackQuery, callback_data: SalesDeskCb,
                           pool: asyncpg.Pool) -> None:
    from services import sales_desk
    try:
        ok = await sales_desk.return_to_bot(pool, call.from_user.id, callback_data.b,
                                            callback_data.u)
    except Exception:
        log.exception("sales_desk: return owner=%s bot=%s", call.from_user.id, callback_data.b)
        await safe_answer(call, "❌ Не получилось вернуть диалог, попробуйте ещё раз",
                          show_alert=True)
        return
    await safe_answer(call, "↩️ Диалог снова ведёт бот" if ok
                      else "Диалог уже у бота")


@router.callback_query(SalesDeskCb.filter(F.action == "take"))
async def cb_take_dialog(call: CallbackQuery, callback_data: SalesDeskCb,
                         pool: asyncpg.Pool) -> None:
    from services import sales_desk
    try:
        ok = await sales_desk.take_dialog(pool, call.from_user.id, callback_data.b,
                                          callback_data.u)
    except Exception:
        log.exception("sales_desk: take owner=%s bot=%s", call.from_user.id, callback_data.b)
        await safe_answer(call, "❌ Не получилось забрать диалог, попробуйте ещё раз",
                          show_alert=True)
        return
    if not ok:
        await safe_answer(call, "Этот диалог не найден среди ваших ботов", show_alert=True)
        return
    await safe_answer(call, "🙋 Диалог у вас: бот молчит. Ответьте на уведомление, "
                            "и ответ уйдёт клиенту", show_alert=True)
