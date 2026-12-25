"""Поручение покупателя: /errand или ссылка ?start=errand.

Человек говорит, что ему нужно, и уходит. Сеть сама найдёт и напишет
(services/buyer_errand). Пишем только тому, кто поручение оставил.
"""
from __future__ import annotations

import html
import logging

import asyncpg
from aiogram import F, Router
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

from bot.callbacks import ErrandCb
from bot.states import BuyerErrandFSM
from services import buyer_errand as be

log = logging.getLogger(__name__)
router = Router()

ASK = ("🎯 <b>Поручение покупателя</b>\n\n"
       "Напишите, что вам нужно — и можете закрывать чат. Как только у продавцов "
       "сети появится подходящее, я напишу вам сам.\n\n"
       "Например: <i>iPhone 15 до 25000 до пятницы</i>\n"
       "Потолок цены и срок понимаю из той же строки.")

TOO_MANY = ("Сейчас в работе максимум поручений ({n}). Снимите ненужное в /errands "
            "и оставьте новое.")

NOT_CLEAR = ("Не понял, что искать. Напишите словами сам товар — например "
             "<i>коляска до 8000</i>.")


def _mine_kb(rows: list[dict]):
    kb = InlineKeyboardBuilder()
    for r in rows:
        if str(r.get("status")) == be.ACTIVE:
            kb.button(text=f"✖️ Снять: {str(r.get('query_text') or '')[:20]}",
                      callback_data=ErrandCb(action="drop", eid=int(r["id"])))
    kb.button(text="➕ Оставить поручение", callback_data=ErrandCb(action="again"))
    kb.adjust(1)
    return kb.as_markup()


def render_mine(rows: list[dict]) -> str:
    """Список поручений человека (HTML). ЧИСТАЯ."""
    if not rows:
        return ("У вас нет поручений. Напишите, что ищете, и сеть найдёт это за вас: "
                "/errand")
    out = ["🎯 <b>Ваши поручения</b>", ""]
    for r in rows:
        out.append(f"• {be.describe(dict(r))} — {be.status_ru(r.get('status'))}")
    out.append("")
    out.append("Пишем только по вашим поручениям и только сюда.")
    return "\n".join(out)


async def _ask(message: Message, state: FSMContext) -> None:
    await state.set_state(BuyerErrandFSM.waiting)
    await message.answer(ASK, parse_mode="HTML")


@router.message(Command("errand"))
async def cmd_errand(message: Message, state: FSMContext, pool: asyncpg.Pool) -> None:
    args = (message.text or "").partition(" ")[2].strip()
    if args:
        await _create(message, pool, args, state)
        return
    await _ask(message, state)


@router.message(CommandStart(deep_link=True, magic=F.args == "errand"))
async def start_errand(message: Message, state: FSMContext) -> None:
    await _ask(message, state)


@router.message(Command("errands"))
async def cmd_errands(message: Message, pool: asyncpg.Pool) -> None:
    rows = await be.mine(pool, message.from_user.id)
    await message.answer(render_mine(rows), parse_mode="HTML",
                         reply_markup=_mine_kb(rows))


async def _create(message: Message, pool: asyncpg.Pool, text: str,
                  state: FSMContext) -> None:
    bot_id = None
    try:
        bot_id = (await message.bot.get_me()).id
    except Exception:
        log.debug("buyer_errand: id бота не прочитался", exc_info=True)
    try:
        errand = await be.create(pool, message.from_user.id, text, bot_id=bot_id)
    except Exception:
        log.warning("buyer_errand: поручение не записалось", exc_info=True)
        await message.answer("Поручение не записалось. Попробуйте ещё раз.")
        return
    await state.clear()
    if errand is None:
        live = await be.mine(pool, message.from_user.id)
        active = [r for r in live if str(r.get("status")) == be.ACTIVE]
        if len(active) >= be.MAX_PER_BUYER:
            await message.answer(TOO_MANY.format(n=be.MAX_PER_BUYER))
        else:
            await message.answer(NOT_CLEAR, parse_mode="HTML")
            await state.set_state(BuyerErrandFSM.waiting)
        return
    kb = InlineKeyboardBuilder()
    kb.button(text="📋 Мои поручения", callback_data=ErrandCb(action="list"))
    await message.answer(
        f"✅ Принято: <i>{html.escape(be.describe(errand))}</i>\n\n"
        "Можете закрыть чат. Как найдётся — напишу сюда один раз, и поручение снимется.",
        parse_mode="HTML", reply_markup=kb.as_markup())


# Команды человека остаются командами, даже когда мы ждём поручение.
@router.message(BuyerErrandFSM.waiting, F.text, ~F.text.startswith("/"))
async def got_errand(message: Message, state: FSMContext, pool: asyncpg.Pool) -> None:
    await _create(message, pool, message.text or "", state)


@router.callback_query(ErrandCb.filter(F.action == "drop"))
async def drop_errand(call: CallbackQuery, callback_data: ErrandCb,
                      pool: asyncpg.Pool) -> None:
    done = await be.cancel(pool, int(callback_data.eid), call.from_user.id)
    await call.answer("Поручение снято" if done else "Это поручение уже не в работе")
    rows = await be.mine(pool, call.from_user.id)
    try:
        await call.message.edit_text(render_mine(rows), parse_mode="HTML",
                                     reply_markup=_mine_kb(rows))
    except Exception:
        log.debug("buyer_errand: список не перерисовался", exc_info=True)


@router.callback_query(ErrandCb.filter(F.action == "list"))
async def list_errands(call: CallbackQuery, pool: asyncpg.Pool) -> None:
    await call.answer()
    rows = await be.mine(pool, call.from_user.id)
    await call.message.answer(render_mine(rows), parse_mode="HTML",
                              reply_markup=_mine_kb(rows))


@router.callback_query(ErrandCb.filter(F.action == "again"))
async def again_errand(call: CallbackQuery, state: FSMContext) -> None:
    await call.answer()
    await state.set_state(BuyerErrandFSM.waiting)
    await call.message.answer(ASK, parse_mode="HTML")
