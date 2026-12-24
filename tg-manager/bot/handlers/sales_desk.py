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
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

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
    await safe_answer(call, "↩️ Диалог снова ведёт менеджер продаж" if ok
                      else "Диалог уже у менеджера продаж")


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
            await call.message.edit_reply_markup(
                reply_markup=InlineKeyboardMarkup(inline_keyboard=rows) if rows else None)
        except Exception:
            log.debug("sales_desk: кнопки заказа не убраны", exc_info=True)


# ── Ответ клиенту прямо из темы уведомлений ─────────────────────────────────
# Владелец пишет в теме, куда пришла карточка «клиент просит человека», — и
# сообщение уходит клиенту от имени менеджера продаж: ботом точки или, для
# менеджера на аккаунте, через бизнес-бота от имени аккаунта
# (services/sales_desk.deliver_staff_text). Ответ на саму карточку бота точки
# по-прежнему ведёт релей (bot/handlers/relay.py).

class SalesReplyFSM(StatesGroup):
    pick = State()        # текст есть, ждём выбора клиента
    wait_text = State()   # клиент выбран кнопкой, ждём текст


def _pick_markup(targets: list[dict]) -> InlineKeyboardMarkup:
    from services import sales_desk
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(
        text="✉️ " + sales_desk.target_label(t),
        callback_data=SalesDeskCb(action="to", b=int(t["bot_id"]),
                                  u=int(t["customer_chat_id"])).pack())] for t in targets])


async def _send(message_or_call, pool, http, owner_id: int, b: int, u: int, text: str) -> None:
    from services import sales_desk
    bot = message_or_call.bot
    why = await sales_desk.deliver_staff_text(pool, http, bot, owner_id, b, u, text)
    target = message_or_call.message if isinstance(message_or_call, CallbackQuery) else message_or_call
<<<<<<< HEAD
    if why is not None:
        await target.answer("❌ " + why)
        return
    # Под подтверждением — кнопка вернуть клиента менеджеру, когда разговор закончен.
    await target.answer(
        "✅ Отправлено клиенту от имени менеджера продаж. Менеджер молчит, пока вы ведёте "
        "разговор.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(
            text="↩️ Вернуть менеджеру",
            callback_data=SalesDeskCb(action="ret", b=int(b), u=int(u)).pack())]]))
=======
    await target.answer("✅ Отправлено клиенту от имени менеджера продаж" if why is None
                        else "❌ " + why)
>>>>>>> origin/claude/telegram-bot-services-xfAh6


@router.message(F.text, F.message_thread_id, StateFilter(None), ~F.text.startswith("/"))
async def topic_message_to_customer(message: Message, pool: asyncpg.Pool,
                                    http: aiohttp.ClientSession, state: FSMContext) -> None:
    from aiogram.dispatcher.event.bases import SkipHandler
    from database import db
    from services import sales_desk
    if message.reply_to_message and await db.find_session_by_forwarded_msg(
            pool, message.reply_to_message.message_id, message.from_user.id):
        raise SkipHandler()  # ответ на карточку бота точки — это релей
    targets = await sales_desk.topic_targets(pool, message.from_user.id, message.chat.id,
                                             message.message_thread_id)
    if targets is None:
        raise SkipHandler()
    # Не шаг ввода, а сообщение в теме: каждая ветка отвечает и заканчивает ход.
    if not targets:
        await message.answer(
            f"Сейчас нет клиентов, переданных вам за последние {sales_desk.TOPIC_WINDOW_HOURS} ч, "
            "поэтому сообщение никуда не ушло. Ответьте на карточку нужного клиента.")
    elif len(targets) == 1:
        t = targets[0]
        await _send(message, pool, http, message.from_user.id, int(t["bot_id"]),
                    int(t["customer_chat_id"]), message.text)
    else:
        await state.set_state(SalesReplyFSM.pick)
        await state.update_data(sr_text=message.text)
        await message.answer("Кому отправить это сообщение?", reply_markup=_pick_markup(targets))


@router.callback_query(SalesDeskCb.filter(F.action == "to"))
async def cb_reply_to(call: CallbackQuery, callback_data: SalesDeskCb, pool: asyncpg.Pool,
                      http: aiohttp.ClientSession, state: FSMContext) -> None:
    text = (await state.get_data()).get("sr_text") if await state.get_state() else None
    if text:
        await state.clear()
        await safe_answer(call)
        await _send(call, pool, http, call.from_user.id, callback_data.b, callback_data.u, text)
        return
    await state.set_state(SalesReplyFSM.wait_text)
    await state.update_data(sr_b=callback_data.b, sr_u=callback_data.u)
    await safe_answer(call, "Напишите ответ клиенту следующим сообщением", show_alert=True)


@router.message(SalesReplyFSM.wait_text, F.text, ~F.text.startswith("/"))
async def reply_text_to_customer(message: Message, pool: asyncpg.Pool,
                                 http: aiohttp.ClientSession, state: FSMContext) -> None:
    data = await state.get_data()
    await state.clear()
    await _send(message, pool, http, message.from_user.id, int(data.get("sr_b") or 0),
                int(data.get("sr_u") or 0), message.text)
