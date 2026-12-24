"""Scheduled broadcasts: create, list, cancel."""

from __future__ import annotations
from datetime import datetime, timezone
import asyncpg
from aiogram import Router, F
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message
from bot.callbacks import ScheduleCb, BmCb
from bot.keyboards import (
    schedule_menu,
    back_to_bot,
    schedule_template_list,
    subscription_locked_markup,
)
from bot.states import ScheduleBroadcast
from bot.utils.subscription import require_plan, locked_text
from database import db
from services import owner_time
from aiogram.utils.keyboard import InlineKeyboardBuilder
from bot.utils.op_helpers import safe_answer

router = Router()


def _sch_cancel_kb(bot_id: int) -> object:
    kb = InlineKeyboardBuilder()
    kb.button(text="❌ Отмена", callback_data=ScheduleCb(action="menu", bot_id=bot_id))
    return kb.as_markup()


def _dt_hint(zone) -> str:
    # Время — по поясу владельца из настроек, как в мини-аппе. Раньше бот
    # просил «серверное (UTC)», и та же рассылка уходила на час-три позже,
    # чем человек вписал, а мини-апп показывал её на другом времени.
    return (
        "Введите дату и время в формате:\n"
        "<code>25.12.2025 15:30</code> или <code>25.12 15:30</code>\n\n"
        f"Время {owner_time.zone_hint(zone)}."
    )


@router.callback_query(ScheduleCb.filter(F.action == "menu"))
async def cb_schedule_menu(
    callback: CallbackQuery, callback_data: ScheduleCb, pool: asyncpg.Pool
) -> None:
    if not await require_plan(pool, callback.from_user.id, "starter"):
        await safe_answer(callback)
        await callback.message.edit_text(
            locked_text("Расписание рассылок", "starter"),
            parse_mode="HTML",
            reply_markup=subscription_locked_markup("starter", back_callback=BmCb(action="broadcasts")),
        )
        return

    row = await db.get_bot(pool, callback_data.bot_id, callback.from_user.id)
    if not row:
        await callback.answer("Бот не найден.", show_alert=True)
        return
    await safe_answer(callback)
    schedules = await db.get_bot_schedules(pool, callback_data.bot_id, limit=10)
    label = f"@{row['username']}" if row["username"] else row["first_name"]
    safe_label = label.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

    status_emoji = {"pending": "⏳", "done": "✅", "cancelled": "❌", "missed": "⚠️"}
    zone = await owner_time.owner_zone(pool, callback.from_user.id)
    lines = []
    for s in schedules:
        emoji = status_emoji.get(s["status"], "❓")
        dt = owner_time.fmt_local(s["execute_at"], zone)
        preview = s["message_text"][:35].replace("\n", " ")
        safe_preview = (
            preview.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        )
        lines.append(f"{emoji} {dt} — {safe_preview}…")

    body = "\n".join(lines) if lines else "Запланированных рассылок пока нет."
    await callback.message.edit_text(
        f"⏰ <b>Расписание — {safe_label}</b>\n\n"
        "📌 <b>Что это?</b>\n"
        "Расписание позволяет запланировать рассылку заранее. Вы пишете текст сейчас, указываете дату и время — и бот сам отправит сообщение всем подписчикам в нужный момент, даже если вы спите.\n\n"
        "💡 <b>Например:</b> запланируйте поздравление с праздником на 00:00, или акцию на пятницу вечером.\n\n"
        f"{body}",
        parse_mode="HTML",
        reply_markup=schedule_menu(callback_data.bot_id, schedules),
    )


@router.callback_query(ScheduleCb.filter(F.action == "create"))
async def cb_schedule_create(
    callback: CallbackQuery, callback_data: ScheduleCb, state: FSMContext
) -> None:
    await safe_answer(callback)
    await state.set_state(ScheduleBroadcast.waiting_message)
    await state.update_data(bot_id=callback_data.bot_id)
    await callback.message.edit_text(
        "⏰ <b>Запланировать рассылку — шаг 1/2</b>\n\n"
        "Напишите текст сообщения.\n\n"
        "Поддерживается HTML: <code>&lt;b&gt;</code>, <code>&lt;i&gt;</code>, "
        "<code>&lt;a href=...&gt;</code>",
        parse_mode="HTML",
        reply_markup=_sch_cancel_kb(callback_data.bot_id),
    )


@router.message(ScheduleBroadcast.waiting_message)
async def msg_schedule_message(message: Message, state: FSMContext, pool: asyncpg.Pool) -> None:
    text = message.text or message.caption or ""
    if not text or not text.strip():
        data = await state.get_data()
        await message.answer(
            "❌ Текст не может быть пустым. Попробуйте ещё раз:",
            reply_markup=_sch_cancel_kb(data.get("bot_id", 0)),
        )
        return
    await state.update_data(text=text)
    await state.set_state(ScheduleBroadcast.waiting_datetime)
    data = await state.get_data()
    zone = await owner_time.owner_zone(pool, message.from_user.id)
    await message.answer(
        f"⏰ <b>Шаг 2/2: Дата и время запуска</b>\n\n{_dt_hint(zone)}",
        parse_mode="HTML",
        reply_markup=_sch_cancel_kb(data.get("bot_id", 0)),
    )


@router.message(ScheduleBroadcast.waiting_datetime, F.text)
async def msg_schedule_datetime(
    message: Message, state: FSMContext, pool: asyncpg.Pool
) -> None:
    if not await require_plan(pool, message.from_user.id, "starter"):
        await state.clear()
        await message.answer(
            locked_text("Расписание рассылок", "starter"),
            parse_mode="HTML",
            reply_markup=subscription_locked_markup("starter", back_callback=BmCb(action="broadcasts")),
        )
        return
    data = await state.get_data()
    bot_id = data["bot_id"]
    raw = message.text.strip() if message.text else ""

    zone = await owner_time.owner_zone(pool, message.from_user.id)
    execute_at = owner_time.parse_local(raw, zone)

    if not execute_at:
        await message.answer(
            f"❌ Неверный формат даты.\n\n{_dt_hint(zone)}",
            parse_mode="HTML",
            reply_markup=_sch_cancel_kb(bot_id),
        )
        return

    if execute_at <= datetime.now(timezone.utc):
        await message.answer(
            "❌ Время запуска должно быть в будущем. Введите снова:",
            reply_markup=_sch_cancel_kb(bot_id),
        )
        return

    # Переходим к выбору повторяемости (once / hourly / 12h / daily / weekly).
    await state.update_data(execute_at=execute_at.isoformat())
    await state.set_state(ScheduleBroadcast.waiting_repeat)
    kb = InlineKeyboardBuilder()
    kb.button(text="1️⃣ Один раз", callback_data=ScheduleCb(action="rep_once", bot_id=bot_id))
    kb.button(text="⏱ Каждый час", callback_data=ScheduleCb(action="rep_hourly", bot_id=bot_id))
    kb.button(text="🕛 Каждые 12ч", callback_data=ScheduleCb(action="rep_12h", bot_id=bot_id))
    kb.button(text="📅 Ежедневно", callback_data=ScheduleCb(action="rep_daily", bot_id=bot_id))
    kb.button(text="🗓 Еженедельно", callback_data=ScheduleCb(action="rep_weekly", bot_id=bot_id))
    kb.button(text="❌ Отмена", callback_data=ScheduleCb(action="menu", bot_id=bot_id))
    kb.adjust(1, 2, 2, 1)
    await message.answer(
        f"🔁 <b>Повторять рассылку?</b>\n\n"
        f"🕐 Первый запуск: <b>{owner_time.fmt_local(execute_at, zone)}</b>\n\n"
        "Выберите периодичность:",
        parse_mode="HTML",
        reply_markup=kb.as_markup(),
    )


_REPEAT_INTERVALS = {
    "rep_once": 0,
    "rep_hourly": 60,
    "rep_12h": 720,
    "rep_daily": 1440,
    "rep_weekly": 10080,
}
_REPEAT_LABELS = {
    0: "один раз",
    60: "каждый час",
    720: "каждые 12 часов",
    1440: "ежедневно",
    10080: "еженедельно",
}


@router.callback_query(
    ScheduleBroadcast.waiting_repeat,
    ScheduleCb.filter(F.action.in_(set(_REPEAT_INTERVALS.keys()))),
)
async def cb_schedule_repeat(
    callback: CallbackQuery, callback_data: ScheduleCb, state: FSMContext, pool: asyncpg.Pool
) -> None:
    """Финальный шаг: создать (возможно повторяемую) отложенную рассылку."""
    await safe_answer(callback)
    data = await state.get_data()
    await state.clear()
    bot_id = callback_data.bot_id
    text = data.get("text") or ""
    raw_dt = data.get("execute_at")
    if not text or not raw_dt:
        await callback.message.edit_text(
            "❌ Сессия истекла, начните заново.", reply_markup=back_to_bot(bot_id)
        )
        return
    try:
        execute_at = datetime.fromisoformat(raw_dt)
    except ValueError:
        await callback.message.edit_text(
            "❌ Ошибка даты, начните заново.", reply_markup=back_to_bot(bot_id)
        )
        return

    if execute_at.tzinfo is None:
        # Состояние, начатое до обновления, хранило наивное UTC.
        execute_at = execute_at.replace(tzinfo=timezone.utc)
    zone = await owner_time.owner_zone(pool, callback.from_user.id)
    interval = _REPEAT_INTERVALS.get(callback_data.action, 0)
    schedule_id = await db.create_scheduled(
        pool, bot_id, text, execute_at, callback.from_user.id,
        repeat_interval_min=interval,
    )
    repeat_line = (
        f"🔁 Повтор: <b>{_REPEAT_LABELS.get(interval, str(interval) + ' мин')}</b>\n"
        if interval else ""
    )
    await callback.message.edit_text(
        f"✅ Рассылка запланирована!\n\n"
        f"🕐 Время: <b>{owner_time.fmt_local(execute_at, zone)}</b>\n"
        f"{repeat_line}"
        f"ID: <code>#{schedule_id}</code>",
        parse_mode="HTML",
        reply_markup=back_to_bot(bot_id),
    )


@router.callback_query(ScheduleCb.filter(F.action == "cancel"))
async def cb_schedule_cancel(
    callback: CallbackQuery, callback_data: ScheduleCb, pool: asyncpg.Pool
) -> None:

    cancelled = await db.cancel_scheduled(
        pool, callback_data.schedule_id, callback.from_user.id
    )
    if not cancelled:
        await callback.answer(
            "❌ Не удалось отменить. Рассылка уже выполнена или не найдена.",
            show_alert=True,
        )
        return
    await callback.answer("✅ Рассылка отменена.")
    schedules = await db.get_bot_schedules(pool, callback_data.bot_id, limit=10)
    await callback.message.edit_reply_markup(
        reply_markup=schedule_menu(callback_data.bot_id, schedules)
    )


@router.callback_query(ScheduleCb.filter(F.action == "from_template"))
async def cb_schedule_from_template(
    callback: CallbackQuery, callback_data: ScheduleCb, pool: asyncpg.Pool
) -> None:

    row = await db.get_bot(pool, callback_data.bot_id, callback.from_user.id)
    if not row:
        await callback.answer("Бот не найден.", show_alert=True)
        return
    templates = await db.get_templates(pool, callback.from_user.id)
    if not templates:
        await callback.answer(
            "Нет шаблонов. Создайте шаблон в разделе шаблонов.", show_alert=True
        )
        return
    await safe_answer(callback)
    await callback.message.edit_text(
        "📋 <b>Выберите шаблон для планирования:</b>",
        parse_mode="HTML",
        reply_markup=schedule_template_list(callback_data.bot_id, templates),
    )


@router.callback_query(ScheduleCb.filter(F.action == "use_template"))
async def cb_schedule_use_template(
    callback: CallbackQuery,
    callback_data: ScheduleCb,
    state: FSMContext,
    pool: asyncpg.Pool,
) -> None:

    # schedule_id repurposed as template_id here
    template = await db.get_template(
        pool, callback_data.schedule_id, callback.from_user.id
    )
    if not template:
        await callback.answer("Шаблон не найден.", show_alert=True)
        return
    await safe_answer(callback)
    await state.set_state(ScheduleBroadcast.waiting_datetime)
    await state.update_data(bot_id=callback_data.bot_id, text=template["text"])
    safe_name = (
        template["name"].replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    )
    await callback.message.edit_text(
        f"📋 Шаблон: <b>{safe_name}</b>\n\n"
        "Введите дату и время отправки (формат: ДД.ММ.ГГГГ ЧЧ:ММ):",
        parse_mode="HTML",
        reply_markup=_sch_cancel_kb(callback_data.bot_id),
    )
