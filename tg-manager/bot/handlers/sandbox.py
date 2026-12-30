"""Песочница изменений: /sandbox — правка продавца сначала на прошлом, потом в бой.

Правка словами ложится в черновик, прогоняется на прошлых ответах и — по
желанию — через настоящую модель на нескольких диалогах. В работу она уходит
только нажатием «Применить» (services/sandbox).
"""
from __future__ import annotations

import logging

from aiogram import F, Router
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from bot.utils.op_helpers import cancel_kb, terminal_kb
from services import sandbox as sb

log = logging.getLogger(__name__)
router = Router(name="sandbox")


class SandboxFSM(StatesGroup):
    waiting = State()


def _kb(persona_id: int | None, trial_done: bool = False) -> InlineKeyboardMarkup:
    kb = [[InlineKeyboardButton(text=b["text"], callback_data=b["callback_data"])
           for b in line] for line in sb.buttons(persona_id, trial_done)]
    base = terminal_kb()
    if getattr(base, "inline_keyboard", None):
        kb.extend(base.inline_keyboard)
    return InlineKeyboardMarkup(inline_keyboard=kb) if kb else base


@router.message(Command("sandbox"), F.chat.type == "private")
async def cmd_sandbox(message: Message, state: FSMContext, pool=None) -> None:
    if pool is None:
        await message.answer("Сначала подключите менеджера продаж: /shop",
                             reply_markup=terminal_kb())
        return
    await state.set_state(SandboxFSM.waiting)
    await message.answer(
        "🧪 <b>Песочница изменений</b>\n\n"
        "Напишите правку продавцу словами — например «не пиши «прилетит»» или "
        "«отвечай короче, 2 предложения». Я прогоню её по прошлым ответам и "
        "покажу, чего она коснулась бы. В работу правка уйдёт только после "
        "вашего нажатия.",
        parse_mode="HTML", reply_markup=cancel_kb())


@router.message(CommandStart(deep_link=True, magic=F.args == "sandbox"),
                F.chat.type == "private")
async def start_sandbox(message: Message, state: FSMContext, pool=None) -> None:
    await cmd_sandbox(message, state, pool)


@router.message(SandboxFSM.waiting, F.text, ~F.text.startswith("/"))
async def got_edit(message: Message, state: FSMContext, pool=None) -> None:
    if pool is None:
        await state.clear()
        await message.answer("Сначала подключите менеджера продаж: /shop",
                             reply_markup=terminal_kb())
        return
    uid = int(message.from_user.id)
    said = (message.text or "").strip()
    try:
        res = await sb.stage(pool, uid, said)
    except Exception:
        log.warning("sandbox: правка не разобрана", exc_info=True)
        await state.clear()
        await message.answer("Песочница сейчас не собралась. Попробуйте ещё раз позже.",
                             reply_markup=terminal_kb())
        return
    await state.clear()
    if not res.get("persona"):
        await message.answer("Сначала подключите менеджера продаж: /shop",
                             reply_markup=terminal_kb())
        return
    text = sb.screen_text(said, res["check"], res.get("counted"), res.get("diff"))
    await message.answer(text, parse_mode="HTML",
                         reply_markup=_kb(int(res["persona"]["id"])))


@router.callback_query(F.data.startswith(sb.CB))
async def cb_sandbox(call: CallbackQuery, pool=None) -> None:
    action, persona_id = sb.parse_cb(call.data or "")
    if not action or pool is None:
        await call.answer("Кнопка устарела", show_alert=False)
        return
    uid = int(call.from_user.id)
    draft = await sb.load(pool, uid)
    if not draft or int(draft.get("persona_id") or 0) != persona_id:
        await call.answer("Этой правки больше нет в песочнице", show_alert=True)
        return
    if action == "drop":
        await sb.drop(pool, uid)
        await call.answer("Правка убрана")
        await call.message.answer("Правку убрал, в работу она не пошла.",
                                 reply_markup=terminal_kb())
        return
    if action == "apply":
        ok = await sb.apply(pool, uid, persona_id)
        await call.answer("Применил" if ok else "Не вышло применить",
                          show_alert=not ok)
        await call.message.answer(
            "Правка в работе — продавец отвечает по ней со следующего сообщения."
            if ok else "Применить не вышло: правка или персона больше не ваши.",
            reply_markup=terminal_kb())
        return
    # Исторический прогон — только для владельца в личном чате.
    chat = getattr(call.message, "chat", None)
    if (getattr(chat, "type", None) != "private"
            or getattr(chat, "id", None) != uid):
        await call.answer("Прогон доступен только в вашем личном чате.", show_alert=True)
        return
    await call.answer(f"Проверяю {sb.TRIAL} диалога локально…")
    try:
        persona = await sb.trial_persona(pool, uid, persona_id)
        if not persona:
            await call.message.answer("Персона этой правки больше не доступна.",
                                      reply_markup=terminal_kb())
            return
        said = draft.get("said") or ""
        after = sb.proposed(persona, said)
        pairs = await sb.trial_pairs(pool, uid)
        if await sb.load(pool, uid) != draft:
            await call.message.answer("Правка изменилась. Откройте песочницу снова.",
                                      reply_markup=terminal_kb())
            return
        trial = await sb.run_trial(after, pairs, owner_id=uid)
        check = sb.understand(said)
        counted = None
        if check.get("kind"):
            counted = sb.touched(check, await sb.past_replies(pool, uid))
        text = sb.screen_text(said, check, counted, sb.prompt_diff(persona, after, []),
                              trial)
        if await sb.load(pool, uid) != draft:
            await call.message.answer("Правка изменилась. Откройте песочницу снова.",
                                      reply_markup=terminal_kb())
            return
    except Exception:
        log.warning("sandbox: local trial unavailable")
        await call.message.answer("Не удалось подтвердить локальный прогон. Повторите позже.",
                                  reply_markup=terminal_kb())
        return
    await call.message.answer(text, parse_mode="HTML",
                             reply_markup=_kb(persona_id, trial_done=True))
