"""Каталог полки: приватное фото недоступно без локального зрения.

Существующие позиции ждут цены; текстовый ввод остаётся доступен.
"""
from __future__ import annotations

from aiogram import Bot, F, Router
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import Message

from bot.utils.op_helpers import cancel_kb, terminal_kb
from services import shelf_catalog as sc

router = Router(name="shelf_catalog")

ASK = (sc.PHOTO_UNAVAILABLE + " Фото не прочитано, каталог не изменён. "
       "Введите прайс вручную через /shop. Если вы уже на этапе ввода цен, "
       "напишите их текстом.")

NO_SHOP = ("Сначала подключите менеджера продаж — тогда будет куда класть товары: /shop")


class ShelfFSM(StatesGroup):
    photo = State()     # ранее открытый этап фото полки
    price = State()     # ждём цены текстом


async def _persona(pool, uid: int):
    return await pool.fetchrow(
        "SELECT id, owner_id FROM bot_sales_personas "
        " WHERE owner_id=$1 AND is_active ORDER BY id LIMIT 1", int(uid))


@router.message(Command("shelf"), F.chat.type == "private")
async def cmd_shelf(message: Message, state: FSMContext, pool=None) -> None:
    if pool is None or not await _persona(pool, message.from_user.id):
        await message.answer(NO_SHOP, reply_markup=terminal_kb())
        return
    await message.answer(ASK, reply_markup=cancel_kb())


@router.message(CommandStart(deep_link=True, magic=F.args == "shelf"), F.chat.type == "private")
async def start_shelf(message: Message, state: FSMContext, pool=None) -> None:
    await cmd_shelf(message, state, pool)


@router.message(ShelfFSM.photo, F.photo)
async def got_photo(message: Message, bot: Bot, state: FSMContext, pool=None) -> None:
    persona = await _persona(pool, message.from_user.id) if pool is not None else None
    if not persona:
        await state.clear()
        await message.answer(NO_SHOP, reply_markup=terminal_kb())
        return
    # Recognition is unavailable. Do not download, inspect, or modify a private
    # photo; retain the existing FSM/pending catalog untouched.
    await message.answer(ASK, reply_markup=cancel_kb())


@router.message(ShelfFSM.price, F.voice | F.audio | F.text)
async def got_prices(message: Message, bot: Bot, state: FSMContext, pool=None) -> None:
    persona = await _persona(pool, message.from_user.id) if pool is not None else None
    if not persona:
        await state.clear()
        await message.answer(NO_SHOP, reply_markup=terminal_kb())
        return
    said = (message.text or "").strip()
    if message.voice or message.audio:
        from services.sales_senses import SPEECH_UNAVAILABLE
        await message.answer(SPEECH_UNAVAILABLE + " Напишите цены текстом: "
                             "«медовик 1500, эклеры 100».", reply_markup=cancel_kb())
        return
    waiting = await sc.waiting(pool, int(persona["id"]))
    prices = sc.voice_prices(said, [w["name"] for w in waiting])
    done = await sc.apply_prices(pool, int(persona["id"]), prices)
    left = await sc.waiting(pool, int(persona["id"]))
    if not done:
        await message.answer(
            ("Не понял, какому товару какая цена. Назовите по одному: "
             f"«{waiting[0]['name']} — 1500»." if waiting else "Все позиции уже с ценой."),
            reply_markup=cancel_kb() if waiting else terminal_kb())
        return
    tail = (f"\n\nЖдут цену: {len(left)} — {', '.join(w['name'] for w in left[:5])}"
            if left else "\n\nВсе позиции с ценой и включены.")
    if left:
        await message.answer(f"✅ Поставил цену: {done}." + tail, reply_markup=cancel_kb())
    else:
        await state.clear()
        await message.answer(f"✅ Поставил цену: {done}." + tail, reply_markup=terminal_kb())
