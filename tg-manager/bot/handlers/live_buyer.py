"""Цена живого покупателя: /buyer — цепочка по каждой ссылке кампании.

Расчёт — services/live_buyer. Расход владелец называет сам: система его не знает.
"""
from __future__ import annotations

import logging

from aiogram import F, Router
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import Message

from bot.utils.op_helpers import cancel_kb, terminal_kb
from services import live_buyer as lb

log = logging.getLogger(__name__)
router = Router(name="live_buyer")


class BuyerFSM(StatesGroup):
    waiting_spend = State()


@router.message(Command("buyer"), F.chat.type == "private")
async def cmd_buyer(message: Message, state: FSMContext, pool=None) -> None:
    if pool is None:
        await message.answer("Сначала подключите бота: /bots",
                             reply_markup=terminal_kb())
        return
    try:
        rows = await lb.report(pool, int(message.from_user.id))
    except Exception:
        log.warning("live_buyer: цепочка не собралась", exc_info=True)
        await message.answer("Цепочка сейчас не собралась. Попробуйте позже.",
                             reply_markup=terminal_kb())
        return
    if not rows:
        await message.answer(lb.report_text(rows), parse_mode="HTML",
                             reply_markup=terminal_kb())
        return
    await state.set_state(BuyerFSM.waiting_spend)
    await state.update_data(links=lb.links_of(rows))
    await message.answer(
        lb.report_text(rows)
        + "\n\nЧтобы посчитать цену покупателя, напишите расход так: "
          "«название ссылки — 1500 грн».",
        parse_mode="HTML", reply_markup=cancel_kb())


@router.message(CommandStart(deep_link=True, magic=F.args == "buyer"),
                F.chat.type == "private")
async def start_buyer(message: Message, state: FSMContext, pool=None) -> None:
    await cmd_buyer(message, state, pool)


@router.message(BuyerFSM.waiting_spend, F.text, ~F.text.startswith("/"))
async def got_spend(message: Message, state: FSMContext, pool=None) -> None:
    if pool is None:
        await state.clear()
        await message.answer("Сначала подключите бота: /bots",
                             reply_markup=terminal_kb())
        return
    said = (message.text or "").strip()
    links = (await state.get_data()).get("links") or {}
    name, _, amount = said.partition("—")
    if not amount:
        name, _, amount = said.rpartition("-")
    link_id = links.get(name.strip().lower())
    parsed = lb.parse_spend(amount) if amount else None
    if not link_id or not parsed:
        await message.answer(
            "Не понял, по какой ссылке и сколько. Нужно так: "
            "«название ссылки — 1500 грн». Названия ссылок — в списке выше.",
            reply_markup=cancel_kb())
        return
    await lb.set_spend(pool, int(message.from_user.id), int(link_id), parsed[0],
                       parsed[1])
    rows = await lb.report(pool, int(message.from_user.id))
    await state.clear()
    await message.answer(lb.report_text(rows), parse_mode="HTML",
                         reply_markup=terminal_kb())
