"""Каталог по фото полки: /shelf — снять витрину, назвать цены голосом.

Фото разбирает зрячая модель (services/shelf_catalog), цены ставит человек.
Товар без цены заводится выключенным и не продаётся.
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
from services import shelf_catalog as sc

log = logging.getLogger(__name__)
router = Router(name="shelf_catalog")

ASK = ("📸 <b>Каталог по фото полки</b>\n\n"
       "Снимите полку, витрину или вешалку одним кадром и пришлите фото сюда. "
       "Я перечислю, что вижу, и заведу позиции в прайс <b>без цены</b> — "
       "продаваться они не будут, пока вы не назовёте цену.\n\n"
       "Потом назовите цены голосом или напишите текстом: «медовик 1500, эклеры 100».")

NO_SHOP = ("Сначала подключите менеджера продаж — тогда будет куда класть товары: /shop")


class ShelfFSM(StatesGroup):
    photo = State()     # ждём фото полки
    price = State()     # ждём цены голосом или текстом


async def _persona(pool, uid: int):
    return await pool.fetchrow(
        "SELECT id, owner_id FROM bot_sales_personas "
        " WHERE owner_id=$1 AND is_active ORDER BY id LIMIT 1", int(uid))


@router.message(Command("shelf"), F.chat.type == "private")
async def cmd_shelf(message: Message, state: FSMContext, pool=None) -> None:
    if pool is None or not await _persona(pool, message.from_user.id):
        await message.answer(NO_SHOP, reply_markup=terminal_kb())
        return
    await state.set_state(ShelfFSM.photo)
    await message.answer(ASK, parse_mode="HTML", reply_markup=cancel_kb())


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
    wait = await message.answer("Смотрю, что на полке…")
    buf = io.BytesIO()
    try:
        await bot.download(message.photo[-1], destination=buf)
        names = await sc.read_shelf(buf.getvalue(), int(message.from_user.id))
    except Exception:
        log.exception("shelf_catalog: фото не разобрано uid=%s", message.from_user.id)
        await wait.edit_text("⚠️ Не получилось прочитать фото. Снимите полку ближе, "
                             "одним кадром.", reply_markup=cancel_kb())
        return
    added = await sc.add_drafts(pool, int(persona["id"]), int(message.from_user.id), names)
    waiting = await sc.waiting(pool, int(persona["id"]))
    if waiting:
        await state.set_state(ShelfFSM.price)
        await wait.edit_text(sc.report(added, waiting), parse_mode="HTML",
                             reply_markup=cancel_kb())
    else:
        await state.clear()
        await wait.edit_text(sc.report(added, waiting), parse_mode="HTML",
                             reply_markup=terminal_kb())


async def _heard_prices(message: Message, bot: Bot) -> str:
    """Цены голосом: распознаются локально (services/local_stt). Не вышло —
    ответ уже ушёл, а шаг цены остаётся открытым."""
    from services.sales_senses import (SPEECH_FAILED, SPEECH_UNAVAILABLE, VOICE_MAX_SEC,
                                       speech_ready, transcribe)
    media = message.voice or message.audio
    if not speech_ready():
        await message.answer(SPEECH_UNAVAILABLE + " Напишите цены текстом: "
                             "«медовик 1500, эклеры 100».", reply_markup=cancel_kb())
        return ""
    if int(getattr(media, "duration", 0) or 0) > VOICE_MAX_SEC:
        await message.answer("Запись слишком длинная. Назовите цены короче или напишите текстом.",
                             reply_markup=cancel_kb())
        return ""
    said = ""
    try:
        buf = await bot.download(media)
        said = await transcribe(buf.read() if buf else b"", "prices", int(message.from_user.id)) or ""
    except Exception:
        log.warning("shelf_catalog: цены голосом не разобраны", exc_info=True)
    if not said:
        await message.answer(SPEECH_FAILED + " Назовите цены ещё раз или напишите текстом: "
                             "«медовик 1500, эклеры 100».", reply_markup=cancel_kb())
    return said.strip()


@router.message(ShelfFSM.price, F.voice | F.audio | F.text)
async def got_prices(message: Message, bot: Bot, state: FSMContext, pool=None) -> None:
    persona = await _persona(pool, message.from_user.id) if pool is not None else None
    if not persona:
        await state.clear()
        await message.answer(NO_SHOP, reply_markup=terminal_kb())
        return
    said = (message.text or "").strip()
    if message.voice or message.audio:
        said = await _heard_prices(message, bot)
        if not said:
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
