"""Продажи обратно в рекламу: /adpost — адрес отчёта и что в него уходит.

Отправки и их границы — services/ad_conversions. Без адреса не уходит ничего.
"""
from __future__ import annotations

import logging

from aiogram import F, Router
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import Message

from bot.utils.op_helpers import cancel_kb, terminal_kb
from services import ad_conversions as ad

log = logging.getLogger(__name__)
router = Router(name="ad_conversions")


class AdPostFSM(StatesGroup):
    waiting_url = State()


@router.message(Command("adpost"), F.chat.type == "private")
async def cmd_adpost(message: Message, state: FSMContext, pool=None) -> None:
    if pool is None:
        await message.answer("Сначала подключите бота: /bots",
                             reply_markup=terminal_kb())
        return
    uid = int(message.from_user.id)
    try:
        url = await ad.url_of(pool, uid)
        rows = await ad.pending(pool, uid)
    except Exception:
        log.warning("ad_conversions: экран не собрался", exc_info=True)
        await message.answer("Экран сейчас не собрался. Попробуйте позже.",
                             reply_markup=terminal_kb())
        return
    await state.set_state(AdPostFSM.waiting_url)
    await message.answer(
        ad.screen_text(url, rows)
        + "\n\nПришлите адрес отчёта (https://…), «отправить» — чтобы отправить "
          "сейчас, или «убрать» — чтобы отключить отправки.",
        parse_mode="HTML", reply_markup=cancel_kb())


@router.message(CommandStart(deep_link=True, magic=F.args == "adpost"),
                F.chat.type == "private")
async def start_adpost(message: Message, state: FSMContext, pool=None) -> None:
    await cmd_adpost(message, state, pool)


@router.message(AdPostFSM.waiting_url, F.text, ~F.text.startswith("/"))
async def got_url(message: Message, state: FSMContext, pool=None) -> None:
    if pool is None:
        await state.clear()
        await message.answer("Сначала подключите бота: /bots",
                             reply_markup=terminal_kb())
        return
    uid = int(message.from_user.id)
    said = (message.text or "").strip()
    low = said.lower()
    if low in ("убрать", "отключить", "выключить"):
        await ad.forget_url(pool, uid)
        await state.clear()
        await message.answer("Отправки отключил: теперь рекламе ничего не уходит.",
                             reply_markup=terminal_kb())
        return
    if low in ("отправить", "отправь", "сейчас"):
        result = await ad.push(pool, uid)
        rows = await ad.pending(pool, uid)
        await state.clear()
        await message.answer(ad.screen_text(result["url"], rows, result),
                             parse_mode="HTML", reply_markup=terminal_kb())
        return
    if not await ad.set_url(pool, uid, said):
        await message.answer("Это не похоже на адрес отчёта. Нужен адрес, "
                             "начинающийся с https:// — его даёт рекламная "
                             "система или рекламщик.", reply_markup=cancel_kb())
        return
    rows = await ad.pending(pool, uid)
    await state.clear()
    await message.answer(ad.screen_text(await ad.url_of(pool, uid), rows),
                         parse_mode="HTML", reply_markup=terminal_kb())
