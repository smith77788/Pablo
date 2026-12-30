"""Что сделать с присланным (services/inbox_choice): выбор кнопками вместо догадки.

Сюда приходит то, что прислали без вопроса бота: @канал или ссылка на него,
пересланное сообщение, прайс текстом. Бот показывает подходящие действия, а
выполняет их прежний код раздела. Шаг, который явно ждёт ввода, сюда не
доходит: у него своё состояние, и ответ идёт прямо в шаг.

Роутер стоит до pay_check и channel_checkup в main.build_dispatcher: раньше они
сами забирали пересланное объявление и @канал.
"""
from __future__ import annotations

import logging
import secrets
from typing import Any

from aiogram import F, Router
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)
from services import inbox_choice as ic

log = logging.getLogger(__name__)
router = Router(name="inbox_choice")

PREFIX = "ib:"
DISMISS = "x"
KEEP = 5          # столько последних присланных помнит меню
STALE = "Это меню устарело. Пришлите ссылку или сообщение ещё раз"


def material_of(message: Message) -> dict | None:
    """Что прислали и что с этим можно сделать; None — предлагать нечего."""
    text = (message.text or message.caption or "").strip()
    if message.forward_origin is not None:
        from bot.handlers import pay_check
        from bot.utils.forward_entity import forward_entity
        ent = forward_entity(message.forward_origin)
        entity = ent if ent and "hidden" not in ent else None
        m = ic.from_forward(text, entity, pay_check.seller_of(message), bool(pay_check._unasked(message)))
        return m if ic.actions(m) else None
    if message.text:
        return ic.from_text(text)
    return None


def keyboard(m: dict, nonce: str) -> InlineKeyboardMarkup:
    rows = [[InlineKeyboardButton(text=ic.LABELS[a], callback_data=f"{PREFIX}{a}:{nonce}")] for a in ic.actions(m)]
    rows.append([InlineKeyboardButton(text="✖️ Ничего не делать", callback_data=f"{PREFIX}{DISMISS}:{nonce}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def offer(message: Message, state: FSMContext, m: dict) -> None:
    """Показать выбор. Присланное хранится в данных шага: в кнопку оно не помещается."""
    nonce = secrets.token_hex(4)
    box = dict((await state.get_data()).get("inbox") or {})
    box[nonce] = m
    await state.update_data(inbox=dict(list(box.items())[-KEEP:]))
    await message.answer(ic.prompt(m), parse_mode=None, reply_markup=keyboard(m, nonce))


async def after_stale_step(message: Message, state: FSMContext) -> None:
    """Брошенный шаг закрыт (bot/utils/fresh_step): сообщение разбирается как обычное."""
    await state.clear()
    m = material_of(message)
    if m:
        await offer(message, state, m)


async def _admin_waits(uid: int, pool) -> bool:
    """Админ на шаге своего раздела (admin_state, не FSM): его текст — ответ шагу."""
    from bot.handlers.admin import _is_admin
    if pool is None or not _is_admin(uid):
        return False
    return bool(await pool.fetchval("SELECT 1 FROM admin_state WHERE admin_id=$1", uid))


async def _material(message: Message, pool=None) -> Any:
    m = material_of(message)
    if not m or (message.from_user and await _admin_waits(message.from_user.id, pool)):
        return False
    return {"material": m}


@router.message(StateFilter(None), F.chat.type == "private", ~F.text.startswith("/"), _material)
async def on_material(message: Message, state: FSMContext, material: dict) -> None:
    await offer(message, state, material)


def _as_clicker(callback: CallbackQuery) -> Message:
    """Сообщение меню от имени нажавшего: действия разделов берут автора из from_user."""
    return callback.message.model_copy(update={"from_user": callback.from_user}).as_(callback.bot)


async def run(action: str, m: dict, message: Message, state: FSMContext, pool) -> None:
    """Выполнить выбранное прежним кодом раздела. message.from_user — кто выбрал."""
    uid = message.from_user.id
    channel = m.get("channel") or ""
    if action == ic.CHECKUP:
        from bot.handlers import channel_checkup
        await channel_checkup._run(message, uid, f"@{channel}", pool)
    elif action == ic.REGDATE:
        from bot.handlers import reg_checker
        if m.get("entity"):
            await reg_checker.show_entity(message, pool, state, m["entity"])
        else:
            await reg_checker._handle_text_entity(message, pool, state, f"@{channel}")
    elif action == ic.PAYCHECK:
        from bot.handlers import pay_check
        await pay_check.check_offer(message, state, pool, m.get("text") or f"@{channel}", m.get("seller") or {})
    elif action in (ic.SHOP_CHANNEL, ic.SHOP_PRICE):
        from bot.handlers import sales_shop
        title = f"Магазин {message.from_user.first_name or ''}".strip()[:80]
        await sales_shop.open_shop(message, pool, uid, channel=channel if action == ic.SHOP_CHANNEL else "",
                                   text=m.get("text") or "", title=title)


@router.callback_query(F.data.startswith(PREFIX))
async def on_pick(callback: CallbackQuery, state: FSMContext, pool=None) -> None:
    action, _, nonce = (callback.data or "")[len(PREFIX):].partition(":")
    box = dict((await state.get_data()).get("inbox") or {})
    m = box.get(nonce)
    if action == DISMISS:
        await callback.answer("Хорошо, ничего не делаю")
        try:
            await callback.message.edit_reply_markup(reply_markup=None)
        except Exception:
            log.debug("inbox_choice: кнопки не убраны", exc_info=True)
        return
    if not m or action not in ic.actions(m) or not isinstance(callback.message, Message):
        await callback.answer(STALE, show_alert=True)
        return
    await callback.answer()
    try:
        await run(action, m, _as_clicker(callback), state, pool)
    finally:
        # Разделы чистят свой шаг (state.clear), а меню должно работать и дальше:
        # после даты создания можно открыть и разбор.
        kept = dict((await state.get_data()).get("inbox") or {})
        kept.update(box)
        await state.update_data(inbox=dict(list(kept.items())[-KEEP:]))
