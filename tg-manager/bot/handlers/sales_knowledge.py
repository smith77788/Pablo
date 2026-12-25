"""Куратор знаний в главном боте: /knowledge.

Кандидаты в базу знаний ботов-продавцов (services/sales_curator.py) владелец
разбирает здесь по одному: «В базу», «Нет», «Ответить» (если бот не знал
ответа). Здесь же — загрузка выгрузки переписки с клиентом из Telegram
Desktop: из неё Куратор достаёт пары «вопрос клиента → ваш ответ».
"""
from __future__ import annotations

import html
import io
import json
import logging

import asyncpg
from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

from bot.callbacks import KnowledgeCb
from bot.states import KnowledgeFSM
from bot.utils.op_helpers import cancel_kb, safe_answer
from bot.utils.owner_error import owner_error

log = logging.getLogger(__name__)
router = Router()


def _private_owner_message(message: Message) -> bool:
    return (message.chat.type == "private" and message.from_user is not None
            and message.chat.id == message.from_user.id)


def _private_owner_callback(call: CallbackQuery) -> bool:
    return (isinstance(call.message, Message) and call.message.chat.type == "private"
            and call.message.chat.id == call.from_user.id)


# The curator handles private client histories and owner decisions. Reject
# group, inaccessible and mismatched-chat events before handlers read anything.
router.message.filter(_private_owner_message)
router.callback_query.filter(_private_owner_callback)

MAX_FILE_BYTES = 20 * 1024 * 1024     # больше Bot API скачать не даст
_PREVIEW = 900


async def _card(pool, owner_id: int, offset: int = 0) -> tuple[str, object]:
    from services import sales_curator as sc
    c = await sc.counts(pool, owner_id)
    total = c["faq"] + c["gap"]
    kb = InlineKeyboardBuilder()
    sizes: list[int] = []
    if not total:
        text = ("🧠 <b>Куратор знаний</b>\n\nНовых знаний нет.\n\n"
                "Сюда попадают ответы ваших сотрудников клиентам, вопросы, на которые "
                "бот не знал ответа, и пары «вопрос → ответ» из вашей переписки с "
                "клиентами. В базу бота знание идёт только после вашего решения.")
        kb.button(text="📥 Загрузить переписку", callback_data=KnowledgeCb(action="upload"))
        return text, kb.as_markup()
    rows = await sc.pending(pool, owner_id, limit=1, offset=offset)
    if not rows and offset:
        offset = 0
        rows = await sc.pending(pool, owner_id, limit=1, offset=0)
    if not rows:
        kb.button(text="🔄 Обновить", callback_data=KnowledgeCb(action="menu"))
        return ("🧠 <b>Куратор знаний</b>\n\nСписок изменился. Обновите его, "
                "чтобы проверить кандидатов.", kb.as_markup())
    cand = rows[0]
    answer = cand["answer"] or "Ответа пока нет: бот не знал, что сказать."
    text = (f"🧠 <b>Куратор знаний</b> — на решении {total}\n\n"
            f"Менеджер: {html.escape(cand['persona'] or '')}\n"
            f"Источник: {sc.SOURCE_LABEL.get(cand['source'], cand['source'])}\n\n"
            f"❓ {html.escape(cand['question'][:_PREVIEW])}\n\n"
            f"💬 {html.escape(answer[:_PREVIEW])}")
    if cand.get("replay") in ("win", "fail"):
        text += ("\n\nℹ️ Историческая симуляция ответа: реальная покупка не подтверждена. "
                 "Решение остаётся за вами.")
    if cand["kind"] == "gap":
        kb.button(text="✍️ Ответить", callback_data=KnowledgeCb(action="answer", i=cand["id"]))
    else:
        kb.button(text="✅ В базу", callback_data=KnowledgeCb(action="ok", i=cand["id"]))
    kb.button(text="✖️ Нет", callback_data=KnowledgeCb(action="no", i=cand["id"]))
    sizes.append(2)
    if total > 1:
        kb.button(text="⏭ Следующее", callback_data=KnowledgeCb(action="next", i=offset + 1))
        sizes.append(1)
    if c["faq"] > 1:
        kb.button(text=f"✅ Все с ответами ({c['faq']})", callback_data=KnowledgeCb(action="all"))
        sizes.append(1)
    kb.button(text="📥 Загрузить переписку", callback_data=KnowledgeCb(action="upload"))
    sizes.append(1)
    kb.adjust(*sizes)
    return text, kb.as_markup()


async def _show(call: CallbackQuery, pool, offset: int = 0) -> None:
    text, markup = await _card(pool, call.from_user.id, offset)
    try:
        await call.message.edit_text(text, parse_mode="HTML", reply_markup=markup)
    except Exception:
        await call.message.answer(text, parse_mode="HTML", reply_markup=markup)


@router.message(Command("knowledge"))
async def cmd_knowledge(message: Message, pool: asyncpg.Pool) -> None:
    text, markup = await _card(pool, message.from_user.id)
    await message.answer(text, parse_mode="HTML", reply_markup=markup)


@router.callback_query(KnowledgeCb.filter(F.action == "menu"))
async def cb_menu(call: CallbackQuery, state: FSMContext, pool: asyncpg.Pool) -> None:
    await state.clear()
    await safe_answer(call)
    await _show(call, pool)


@router.callback_query(KnowledgeCb.filter(F.action == "next"))
async def cb_next(call: CallbackQuery, callback_data: KnowledgeCb, pool: asyncpg.Pool) -> None:
    await safe_answer(call)
    await _show(call, pool, callback_data.i)


@router.callback_query(KnowledgeCb.filter(F.action == "ok"))
async def cb_ok(call: CallbackQuery, callback_data: KnowledgeCb, pool: asyncpg.Pool) -> None:
    from services import sales_curator as sc
    try:
        ok = await sc.approve(pool, call.from_user.id, callback_data.i, call.from_user.id)
    except ValueError as exc:
        await safe_answer(call, owner_error(exc, html_escape=False), show_alert=True)
        return
    await safe_answer(call, "✅ В базе: бот начнёт так отвечать" if ok else "Уже решено")
    await _show(call, pool)


@router.callback_query(KnowledgeCb.filter(F.action == "no"))
async def cb_no(call: CallbackQuery, callback_data: KnowledgeCb, pool: asyncpg.Pool) -> None:
    from services import sales_curator as sc
    ok = await sc.reject(pool, call.from_user.id, callback_data.i, call.from_user.id)
    await safe_answer(call, "Отклонено" if ok else "Уже решено")
    await _show(call, pool)


@router.callback_query(KnowledgeCb.filter(F.action == "all"))
async def cb_all(call: CallbackQuery, pool: asyncpg.Pool) -> None:
    from services import sales_curator as sc
    n = await sc.approve_all(pool, call.from_user.id, call.from_user.id)
    await safe_answer(call, f"✅ В базе: {n}", show_alert=True)
    await _show(call, pool)


@router.callback_query(KnowledgeCb.filter(F.action == "answer"))
async def cb_answer(call: CallbackQuery, callback_data: KnowledgeCb,
                    state: FSMContext) -> None:
    await safe_answer(call)
    await state.set_state(KnowledgeFSM.waiting_answer)
    await state.update_data(cand_id=callback_data.i)
    await call.message.answer(
        "✍️ Напишите ответ, который бот будет давать на этот вопрос. Цены называйте "
        "только те, что есть в прайсе: другие бот клиенту не назовёт.",
        reply_markup=cancel_kb(back=KnowledgeCb(action="menu")))


@router.message(KnowledgeFSM.waiting_answer, F.text)
async def on_answer(message: Message, state: FSMContext, pool: asyncpg.Pool) -> None:
    from services import sales_curator as sc
    data = await state.get_data()
    try:
        ok = await sc.approve(pool, message.from_user.id, int(data.get("cand_id") or 0),
                              message.from_user.id, answer=message.text)
    except ValueError as exc:
        await message.answer("❌ " + owner_error(exc), reply_markup=cancel_kb())
        return
    await state.clear()
    text, markup = await _card(pool, message.from_user.id)
    await message.answer(("✅ Ответ в базе: бот начнёт так отвечать.\n\n" if ok
                          else "Этот вопрос уже решён.\n\n") + text,
                         parse_mode="HTML", reply_markup=markup)


async def _ask_export(target: Message, state: FSMContext, persona_id: int) -> None:
    await state.set_state(KnowledgeFSM.waiting_export)
    await state.update_data(persona_id=int(persona_id))
    await target.answer(
        "📥 Пришлите файл result.json с перепиской с клиентом.\n\n"
        "Как получить: Telegram Desktop → чат с клиентом → ⋮ → «Экспорт истории чата» → "
        "формат JSON. Присылайте по одному файлу на чат, сколько нужно.\n\n"
        "Телефоны, почты, ники и ссылки вычищаются. В базу попадёт только то, что вы "
        "одобрите.",
        reply_markup=cancel_kb(back=KnowledgeCb(action="menu")))


@router.callback_query(KnowledgeCb.filter(F.action == "upload"))
async def cb_upload(call: CallbackQuery, state: FSMContext, pool: asyncpg.Pool) -> None:
    from services import bot_sales_persona as bsp
    personas = await bsp.list_personas(pool, call.from_user.id)
    if not personas:
        await safe_answer(call, "Сначала создайте менеджера продаж в приложении: "
                                "знания нужны конкретному менеджеру", show_alert=True)
        return
    await safe_answer(call)
    if len(personas) == 1:
        await _ask_export(call.message, state, personas[0]["id"])
        return
    kb = InlineKeyboardBuilder()
    for p in personas[:10]:
        kb.button(text=f"🧑‍💼 {p.get('name') or 'Менеджер'}"[:40],
                  callback_data=KnowledgeCb(action="persona", i=int(p["id"])))
    kb.button(text="◀️ Назад", callback_data=KnowledgeCb(action="menu"))
    kb.adjust(1)
    await call.message.answer("Чьи знания пополнить?", reply_markup=kb.as_markup())


@router.callback_query(KnowledgeCb.filter(F.action == "persona"))
async def cb_persona(call: CallbackQuery, callback_data: KnowledgeCb,
                     state: FSMContext) -> None:
    await safe_answer(call)
    await _ask_export(call.message, state, callback_data.i)


@router.message(KnowledgeFSM.waiting_export, F.document)
async def on_export(message: Message, state: FSMContext, pool: asyncpg.Pool) -> None:
    from services import sales_curator as sc
    doc = message.document
    if not (doc.file_name or "").lower().endswith(".json"):
        await message.answer("⚠️ Нужен файл result.json из экспорта чата в формате JSON.",
                             reply_markup=cancel_kb(back=KnowledgeCb(action="menu")))
        return
    if (doc.file_size or 0) > MAX_FILE_BYTES:
        await message.answer("⚠️ Файл больше 20 МБ. Выгрузите чат без медиафайлов: "
                             "в окне экспорта снимите галочки с фото и видео.",
                             reply_markup=cancel_kb(back=KnowledgeCb(action="menu")))
        return
    buf = io.BytesIO()
    try:
        await message.bot.download(doc, destination=buf)
        data = json.loads(buf.getvalue().decode("utf-8"))
    except Exception:
        log.info("sales_knowledge: файл не разобран uid=%s", message.from_user.id)
        await message.answer("⚠️ Не получилось прочитать файл как JSON. Проверьте, что в "
                             "окне экспорта выбран формат JSON, а не HTML.",
                             reply_markup=cancel_kb(back=KnowledgeCb(action="menu")))
        return
    st = await state.get_data()
    try:
        res = await sc.import_export(pool, message.from_user.id, int(st.get("persona_id") or 0),
                                     data, message.from_user.id)
    except ValueError as exc:
        await message.answer("⚠️ " + owner_error(exc),
                             reply_markup=cancel_kb(back=KnowledgeCb(action="menu")))
        return
    kb = InlineKeyboardBuilder()
    kb.button(text="🧠 Разобрать", callback_data=KnowledgeCb(action="menu"))
    await message.answer(
        f"📥 Найдено пар «вопрос → ваш ответ»: {res['pairs']}, новых: {res['added']}.\n"
        "Можно прислать ещё файл или перейти к разбору.",
        reply_markup=kb.as_markup())


@router.message(KnowledgeFSM.waiting_export)
async def on_export_wrong(message: Message) -> None:
    await message.answer("⚠️ Жду файл result.json. Пришлите его как документ.",
                         reply_markup=cancel_kb(back=KnowledgeCb(action="menu")))
