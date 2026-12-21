"""Кнопки пульта продаж у уведомления о заявке бота-продавца.

Уведомление присылает services/sales_desk.py: заказ, просьба позвать человека
или сообщение клиента, пока диалог у человека. Ответ клиенту — «ответом на
сообщение» (bot/handlers/relay.py), а здесь две кнопки:

* «↩️ Вернуть боту» — продавец снова ведёт диалог сам;
* «🙋 Взять диалог» — бот замолкает, дальше отвечает человек.

У заказа — ещё ряд статусов (в пути, выполнен, отменить): клиент получает
сообщение от того же бота (services/sales_orders.set_status).

Владелец проверяется запросом: кнопка несёт только id бота и клиента, а
чужой бот ничего не изменит.
"""
from __future__ import annotations

import logging

import aiohttp
import asyncpg
from aiogram import F, Router
from aiogram.types import CallbackQuery

from bot.callbacks import SalesDeskCb, SalesOrderCb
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


@router.callback_query(SalesOrderCb.filter(F.action == "st"))
async def cb_order_status(call: CallbackQuery, callback_data: SalesOrderCb,
                          pool: asyncpg.Pool, http: aiohttp.ClientSession) -> None:
    from services import sales_orders
    status = callback_data.s
    if status not in sales_orders.STAFF_STATUSES:
        await safe_answer(call, "Такого статуса нет: нажмите кнопку под уведомлением заново", show_alert=True)
        return
    try:
        order = await sales_orders.set_status(pool, http, call.from_user.id,
                                              callback_data.o, status)
    except Exception:
        log.exception("sales_desk: статус заказа %s", callback_data.o)
        await safe_answer(call, "❌ Не получилось сменить статус, попробуйте ещё раз",
                          show_alert=True)
        return
    if not order:
        await safe_answer(call, "Этот заказ не найден среди ваших ботов", show_alert=True)
        return
    label = sales_orders.STATUS_LABEL.get(status, status)
    told = order.get("customer_notified")
    if told is False:
        await safe_answer(call, f"Заказ №{order['id']}: {label}. Клиенту сообщение не "
                                "ушло: напишите ему ответом на уведомление",
                          show_alert=True)
    else:
        await safe_answer(call, f"Заказ №{order['id']}: {label}"
                          + (". Клиенту сообщили" if told else ""))
    if status in ("done", "cancelled") and call.message is not None:
        # Заказ закрыт: ряд статусов больше не нужен, «В сделку» оставляем.
        try:
            kb = call.message.reply_markup
            rows = ([r for i, r in enumerate(kb.inline_keyboard)
                     if i == 0 or any((b.callback_data or "").startswith("sord:inv") for b in r)]
                    if kb else [])
            from aiogram.types import InlineKeyboardMarkup
            await call.message.edit_reply_markup(
                reply_markup=InlineKeyboardMarkup(inline_keyboard=rows) if rows else None)
        except Exception:
            log.debug("sales_desk: кнопки заказа не убраны", exc_info=True)
