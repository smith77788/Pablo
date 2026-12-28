"""Ответ на чужое предложение: /rival — разобрать скриншот или текст конкурента.

Бот готовит ответ МЕНЕДЖЕРУ и ничего не шлёт клиенту: цену в пределах потолка
владельца считает services/rival_offer, отправляет человек.
"""
from __future__ import annotations

import io
import logging

from aiogram import Bot, F, Router
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import Message

from bot.utils.op_helpers import cancel_kb, terminal_kb
from services import rival_offer as ro

log = logging.getLogger(__name__)
router = Router(name="rival_offer")

ASK = ("🧾 <b>Ответ на чужое предложение</b>\n\n"
       "Пришлите скриншот предложения конкурента или просто напишите его словами: "
       "«кроссовки Nike 2500 грн».\n\n"
       "Я найду ваш товар, посчитаю, что можно ответить в пределах вашего потолка "
       "скидки, и дам готовый ответ. <b>Клиенту я ничего не отправляю</b> — "
       "отправляете вы.")

NO_SHOP = "Сначала подключите менеджера продаж: /shop"


class RivalFSM(StatesGroup):
    waiting = State()


async def _persona(pool, uid: int):
    return await pool.fetchrow(
        "SELECT * FROM bot_sales_personas WHERE owner_id=$1 AND is_active "
        " ORDER BY id LIMIT 1", int(uid))


@router.message(Command("rival"), F.chat.type == "private")
async def cmd_rival(message: Message, state: FSMContext, pool=None) -> None:
    if pool is None or not await _persona(pool, message.from_user.id):
        await message.answer(NO_SHOP, reply_markup=terminal_kb())
        return
    await state.set_state(RivalFSM.waiting)
    await message.answer(ASK, parse_mode="HTML", reply_markup=cancel_kb())


@router.message(CommandStart(deep_link=True, magic=F.args == "rival"), F.chat.type == "private")
async def start_rival(message: Message, state: FSMContext, pool=None) -> None:
    await cmd_rival(message, state, pool)


@router.message(RivalFSM.waiting, F.photo | F.text)
async def got_offer(message: Message, bot: Bot, state: FSMContext, pool=None) -> None:
    persona = await _persona(pool, message.from_user.id) if pool is not None else None
    if not persona:
        await state.clear()
        await message.answer(NO_SHOP, reply_markup=terminal_kb())
        return
    said = (message.caption or message.text or "").strip()
    if message.photo:
        wait = await message.answer("Смотрю, что прислал клиент…")
        buf = io.BytesIO()
        try:
            await bot.download(message.photo[-1], destination=buf)
            seen = await ro.read_screenshot(buf.getvalue(), int(message.from_user.id))
        except Exception:
            log.warning("rival_offer: скриншот не разобран", exc_info=True)
            seen = ""
        said = (said + " " + seen).strip()
        await wait.delete()
    rival = ro.price_from_text(said)
    product = await ro.match_own(pool, int(persona["id"]), said)
    if not product:
        await message.answer(
            "Не понял, о каком вашем товаре речь. Напишите его название так, как оно "
            "в прайсе, и цену конкурента: «кроссовки Nike 2500 грн».",
            reply_markup=cancel_kb())
        return
    if not rival:
        await message.answer(
            ro.advice(dict(product), 0, dict(persona)), parse_mode="HTML",
            reply_markup=cancel_kb())
        return
    await state.clear()
    await message.answer(ro.advice(dict(product), int(rival), dict(persona)),
                         parse_mode="HTML", reply_markup=terminal_kb())
