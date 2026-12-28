"""Переезд с любой CRM: /move — владелец присылает выгрузку, бот показывает
разбор и переносит сделки только нажатием.

Разбор, дубли и правила — services/crm_import. Файл принимается только внутри
этого сценария, чтобы не перехватывать чужие документы.
"""
from __future__ import annotations

import io
import logging

from aiogram import F, Router
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from bot.utils.op_helpers import cancel_kb, terminal_kb
from services import crm_import as ci

log = logging.getLogger(__name__)
router = Router(name="crm_import")


class MoveFSM(StatesGroup):
    waiting_file = State()
    confirming = State()


def _kb(token: int) -> InlineKeyboardMarkup:
    kb = [[InlineKeyboardButton(text=b["text"], callback_data=b["callback_data"])
           for b in line] for line in ci.buttons(token)]
    base = terminal_kb()
    if getattr(base, "inline_keyboard", None):
        kb.extend(base.inline_keyboard)
    return InlineKeyboardMarkup(inline_keyboard=kb)


@router.message(Command("move"), F.chat.type == "private")
async def cmd_move(message: Message, state: FSMContext, pool=None) -> None:
    if pool is None:
        await message.answer("Сначала подключите менеджера продаж: /shop",
                             reply_markup=terminal_kb())
        return
    await state.set_state(MoveFSM.waiting_file)
    await message.answer(
        "📦 <b>Переезд с другой CRM</b>\n\n"
        "Пришлите файл выгрузки сделок: CSV или XLSX из amoCRM, Bitrix24 или "
        "обычную таблицу. Первая строка — заголовки столбцов.\n\n"
        "Я покажу, как понял каждый столбец, сколько дублей слил и какие суммы "
        "получились по валютам. Перенос начнётся только после вашего нажатия.",
        parse_mode="HTML", reply_markup=cancel_kb())


@router.message(CommandStart(deep_link=True, magic=F.args == "move"),
                F.chat.type == "private")
async def start_move(message: Message, state: FSMContext, pool=None) -> None:
    await cmd_move(message, state, pool)


@router.message(MoveFSM.waiting_file, F.document)
async def got_file(message: Message, state: FSMContext, pool=None) -> None:
    if pool is None:
        await state.clear()
        await message.answer("Сначала подключите менеджера продаж: /shop",
                             reply_markup=terminal_kb())
        return
    doc = message.document
    if (doc.file_size or 0) > ci.MAX_BYTES:
        await message.answer("Файл больше 20 МБ — бот не может его скачать. "
                             "Выгрузите сделки частями.", reply_markup=cancel_kb())
        return
    uid = int(message.from_user.id)
    await message.answer("Читаю выгрузку…")
    try:
        buf = io.BytesIO()
        await message.bot.download(doc, destination=buf)
        data = buf.getvalue()
        name = (doc.file_name or "").lower()
        rows = ci.read_xlsx(data) if name.endswith((".xlsx", ".xlsm")) else ci.sniff(data)
        plan = ci.parse(rows, await ci.owner_currency(pool, uid))
    except ci.BadExport as bad:
        await message.answer("⚠️ " + bad.reason, reply_markup=cancel_kb())
        return
    except Exception:
        log.exception("crm_import: файл не разобран uid=%s", uid)
        await message.answer("⚠️ Не получилось прочитать файл. Подойдёт CSV "
                             "(UTF-8 или Windows-1251) либо XLSX.",
                             reply_markup=cancel_kb())
        return
    if not plan["deals"]:
        await state.clear()
        await message.answer("В файле не нашлось ни одной сделки с названием или "
                             "клиентом. Перенести нечего.", reply_markup=terminal_kb())
        return
    token = len(plan["deals"])
    await state.set_state(MoveFSM.confirming)
    await state.update_data(crm_import={"deals": plan["deals"], "token": token})
    await message.answer(ci.plan_text(plan), parse_mode="HTML", reply_markup=_kb(token))


@router.message(MoveFSM.waiting_file, F.text, ~F.text.startswith("/"))
async def wrong_input(message: Message) -> None:
    await message.answer("Нужен файл выгрузки — CSV или XLSX. Пришлите его "
                         "документом, не текстом.", reply_markup=cancel_kb())


@router.callback_query(F.data.startswith(ci.CB))
async def cb_move(call: CallbackQuery, state: FSMContext, pool=None) -> None:
    action, token = ci.parse_cb(call.data or "")
    data = (await state.get_data()).get("crm_import") or {}
    if not action or pool is None or int(data.get("token") or 0) != token:
        await call.answer("Кнопка устарела — пришлите файл заново", show_alert=False)
        return
    if action == "no":
        await state.clear()
        await call.answer("Отменил")
        await call.message.answer("Переезд отменил, в CRM ничего не добавилось.",
                                  reply_markup=terminal_kb())
        return
    await call.answer("Переношу…")
    try:
        result = await ci.apply(pool, int(call.from_user.id), data.get("deals") or [])
    except Exception:
        log.exception("crm_import: перенос не удался uid=%s", call.from_user.id)
        await state.clear()
        await call.message.answer("⚠️ Перенос не удался. Прежние сделки не "
                                  "изменились, попробуйте ещё раз.",
                                  reply_markup=terminal_kb())
        return
    await state.clear()
    await call.message.answer(ci.done_text(result), reply_markup=terminal_kb())
