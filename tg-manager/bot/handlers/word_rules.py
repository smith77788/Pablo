"""Настройка словами: /rules — правило маршрутизации, написанное словами.

Каждое правило проверяется на прошлых заказах владельца
(services/word_rules) и выбирает, кому первому уйдёт уведомление о заказе.
"""
from __future__ import annotations

import logging

from aiogram import F, Router
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import Message

from bot.utils.op_helpers import cancel_kb, terminal_kb
from services import word_rules as wr

log = logging.getLogger(__name__)
router = Router(name="word_rules")


class RulesFSM(StatesGroup):
    waiting = State()


async def _screen(pool, uid: int) -> str:
    rules = await wr.load(pool, uid)
    checks = [await wr.check(pool, uid, r) for r in rules]
    return wr.screen_text(rules, checks)


@router.message(Command("rules"), F.chat.type == "private")
async def cmd_rules(message: Message, state: FSMContext, pool=None) -> None:
    if pool is None:
        await message.answer("Сначала подключите менеджера продаж: /shop",
                             reply_markup=terminal_kb())
        return
    await state.set_state(RulesFSM.waiting)
    await message.answer(await _screen(pool, int(message.from_user.id)),
                         parse_mode="HTML", reply_markup=cancel_kb())


@router.message(CommandStart(deep_link=True, magic=F.args == "rules"),
                F.chat.type == "private")
async def start_rules(message: Message, state: FSMContext, pool=None) -> None:
    await cmd_rules(message, state, pool)


@router.message(RulesFSM.waiting, F.text, ~F.text.startswith("/"))
async def got_rule(message: Message, state: FSMContext, pool=None) -> None:
    if pool is None:
        await state.clear()
        await message.answer("Сначала подключите менеджера продаж: /shop",
                             reply_markup=terminal_kb())
        return
    uid = int(message.from_user.id)
    said = (message.text or "").strip()
    if said.lower() in ("сброс", "очистить", "убрать все"):
        was = await wr.forget(pool, uid)
        await state.clear()
        await message.answer(f"Убрал правила: {was}.", reply_markup=terminal_kb())
        return
    res = await wr.add(pool, uid, said)
    rules = await wr.load(pool, uid)
    checks = [await wr.check(pool, uid, r) for r in rules]
    text = wr.screen_text(rules, checks, res.get("skipped"))
    if res.get("saved"):
        await state.clear()
        await message.answer(text, parse_mode="HTML", reply_markup=terminal_kb())
    else:
        await message.answer(text, parse_mode="HTML", reply_markup=cancel_kb())
