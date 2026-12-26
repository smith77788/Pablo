"""Подготовленное второе касание: кнопки карточки и /touch.

Карточку раскладывает services/second_touch.sweep. Клиенту сообщение уходит
только после нажатия «Отправить» — ни обход, ни эта кнопка сами ничего не
рассылают.
"""
from __future__ import annotations

import logging

import aiohttp
from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from bot.utils.op_helpers import terminal_kb
from services import second_touch as st

log = logging.getLogger(__name__)
router = Router(name="second_touch")


@router.callback_query(F.data.startswith(st.CB))
async def cb_touch(call: CallbackQuery, pool=None) -> None:
    parsed = st.parse_cb(call.data or "")
    if not parsed or pool is None:
        await call.answer("Кнопка устарела", show_alert=False)
        return
    action, dialog_id, n = parsed
    dialog = await st.dialog_of(pool, dialog_id, int(call.from_user.id))
    if not dialog:
        await call.answer("Это не ваш диалог", show_alert=True)
        return
    if action == "off":
        await st.turn_off(pool, dialog_id)
        await call.message.edit_text("🙅 Больше касаний по этому диалогу не готовлю.")
        await call.answer()
        return
    if action == "mine":
        await st.mark_sent(pool, dialog_id, n)
        await call.message.edit_text(
            "✏️ Хорошо, это касание за вами: я его не отправлял.")
        await call.answer()
        return
    body = st.draft(
        n, question=st.client_question(dialog.get("history")),
        product=st.product_of(await st.products_of(pool, dialog.get("persona_id")),
                              st.client_question(dialog.get("history"))),
        persona=await st.persona_of(pool, dialog.get("persona_id")))
    async with aiohttp.ClientSession() as http:
        ok = await st.send_touch(pool, http, dialog=dialog, n=n, body=body)
    if ok:
        await call.message.edit_text("📨 Отправлено клиенту.")
        await call.answer()
    else:
        await call.answer("Не отправилось: проверьте, активна ли точка", show_alert=True)


@router.message(Command("touch"), F.chat.type == "private")
async def cmd_touch(message: Message, pool=None) -> None:
    """Что лежит готовым прямо сейчас."""
    if pool is None:
        await message.answer("Сначала подключите менеджера продаж: /shop",
                             reply_markup=terminal_kb())
        return
    uid = int(message.from_user.id)
    rows = [r for r in await st.due(pool) if int(r["owner_id"]) == uid]
    if not rows:
        await message.answer(
            "📨 <b>Подготовленные касания</b>\n\nСейчас готовить нечего: все, кто "
            "написал первым, либо отвечают, либо уже получили оба касания.",
            parse_mode="HTML", reply_markup=terminal_kb())
        return
    for row in rows[:5]:
        card = await st.prepare(pool, row)
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text=b["text"], callback_data=b["callback_data"])
             for b in line] for line in card["buttons"]])
        await message.answer(card["text"], parse_mode="HTML", reply_markup=kb)
