"""Narrative Hub — Cross-Network Narrative Engine UI.

Координированные кампании для создания органических трендов.
Несколько каналов подхватывают одну тему с разных углов в течение 2–6 часов.

Entry: NarrCb(action="menu")
"""

from __future__ import annotations

import html
import logging
from datetime import datetime, timezone

import asyncpg
from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

from bot.callbacks import NarrCb, BmCb
from bot.states import NarrativeFSM
from services import narrative_engine
from services.logger import log_exc_swallow
from bot.utils.op_helpers import safe_answer, when

log = logging.getLogger(__name__)
from bot.utils.fmt import plural  # noqa: E402
from bot.utils.op_helpers import cancel_kb

router = Router(name="narrative_hub")

# ── Constants ─────────────────────────────────────────────────────────────────

_STATUS_ICONS = {
    "draft":     "📝",
    "active":    "🟢",
    "paused":    "⏸",
    "completed": "✅",
    "cancelled": "🚫",
}

_STATUS_LABELS = {
    "draft":     "Черновик",
    "active":    "Активна",
    "paused":    "Пауза",
    "completed": "Завершена",
    "cancelled": "Отменена",
}

_TYPE_LABELS = {
    "trend":     "🌊 Тренд",
    "launch":    "🚀 Запуск",
    "awareness": "📢 Осведомлённость",
    "counter":   "⚔️ Контр-нарратив",
}

_SPREAD_OPTIONS = [2, 3, 4, 6, 8, 12]

_ANGLE_ICONS = {
    "news":     "📰",
    "expert":   "🎓",
    "story":    "📖",
    "stats":    "📊",
    "opinion":  "💬",
    "question": "❓",
    "review":   "🔍",
    "trend":    "📈",
}

_POST_STATUS_ICONS = {
    "pending":   "⏳",
    "published": "✅",
    "failed":    "❌",
    "cancelled": "🚫",
}


# ── Helpers ───────────────────────────────────────────────────────────────────


async def _edit(cb: CallbackQuery, text: str, markup=None) -> None:
    try:
        await cb.message.edit_text(text, parse_mode="HTML", reply_markup=markup)
    except Exception as e:
        err = str(e).lower()
        if "message is not modified" in err:
            return
        if "there is no text in the message to edit" in err:
            try:
                await cb.message.edit_caption(caption=text, parse_mode="HTML", reply_markup=markup)
                return
            except Exception as e:
                log.warning('handler error in _edit: %s', e)
        if "message to edit not found" in err or "message can't be edited" in err:
            await cb.bot.send_message(cb.from_user.id, text, parse_mode="HTML", reply_markup=markup)
        else:
            log.warning("narrative_hub _edit error: %s", e)


def _back_btn() -> InlineKeyboardBuilder:
    kb = InlineKeyboardBuilder()
    kb.button(text="◀️ К кампаниям", callback_data=NarrCb(action="menu"))
    return kb


def _format_dt(dt: datetime | None) -> str:
    if not dt:
        return "—"
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return when(dt)


async def _get_user_channels(pool: asyncpg.Pool, owner_id: int) -> list[dict]:
    """Возвращает каналы пользователя из managed_channels."""
    rows = await pool.fetch(
        "SELECT * FROM managed_channels WHERE owner_id=$1 ORDER BY title",
        owner_id,
    )
    return [dict(r) for r in rows]


# ── Menu ──────────────────────────────────────────────────────────────────────


@router.callback_query(NarrCb.filter(F.action == "menu"))
async def cb_narr_menu(callback: CallbackQuery, pool: asyncpg.Pool, state: FSMContext) -> None:
    await safe_answer(callback)
    await state.clear()

    try:
        campaigns = await narrative_engine.list_campaigns(pool, callback.from_user.id, limit=15)
    except Exception as e:
        log.error("narrative_hub cb_narr_menu: %s", e)
        kb = InlineKeyboardBuilder()
        kb.button(text="◀️ Назад", callback_data=BmCb(action="growth"))
        await callback.message.edit_text(
            "📖 <b>Нарратив</b>\n\n"
            "⚠️ Модуль недоступен — таблицы не созданы в базе данных.\n\n"
            "Администратору необходимо применить миграцию <code>schema_v121.sql</code>.",
            parse_mode="HTML",
            reply_markup=kb.as_markup(),
        )
        return

    active = [c for c in campaigns if c["status"] == "active"]
    paused = [c for c in campaigns if c["status"] == "paused"]
    completed = [c for c in campaigns if c["status"] == "completed"]

    kb = InlineKeyboardBuilder()
    kb.button(text="➕ Новая кампания", callback_data=NarrCb(action="create"))

    # Активные кампании
    for c in active + paused:
        icon = _STATUS_ICONS.get(c["status"], "❓")
        pub = c.get("posts_published", 0)
        total = c.get("posts_total", 0)
        label = f"{icon} {html.escape(c['topic'][:30])} [{pub}/{total}]"
        kb.button(text=label, callback_data=NarrCb(action="detail", campaign_id=c["id"]))

    # Завершённые (последние 5)
    for c in completed[:5]:
        icon = _STATUS_ICONS.get(c["status"], "❓")
        label = f"{icon} {html.escape(c['topic'][:30])}"
        kb.button(text=label, callback_data=NarrCb(action="detail", campaign_id=c["id"]))

    kb.button(text="◀️ Назад", callback_data=BmCb(action="growth"))
    kb.adjust(1)

    active_cnt = len(active)
    total_cnt = len(campaigns)

    text = (
        "🌊 <b>Нарратив</b>\n\n"
        "Координированное создание трендов: несколько каналов подхватывают одну тему\n"
        "с разных углов в течение 2–6 часов, создавая эффект органического тренда.\n\n"
        f"Кампаний: <b>{total_cnt}</b>  |  Активных: <b>{active_cnt}</b>"
    )
    await _edit(callback, text, kb.as_markup())


# ── Create — Step 1: Topic ─────────────────────────────────────────────────────


@router.callback_query(NarrCb.filter(F.action == "create"))
async def cb_narr_create(callback: CallbackQuery, state: FSMContext) -> None:
    await _narrative_privacy_refusal(callback)


@router.message(NarrativeFSM.waiting_topic, F.text)
async def msg_narr_topic(message: Message, state: FSMContext) -> None:
    await message.answer(narrative_engine.privacy_reason())


# ── Create — Step 2: Core message ─────────────────────────────────────────────


@router.message(NarrativeFSM.waiting_core_message, F.text)
async def msg_narr_core(message: Message, state: FSMContext, pool: asyncpg.Pool) -> None:
    await message.answer(narrative_engine.privacy_reason())


# ── Create — Step 3: Channel toggle ───────────────────────────────────────────


@router.callback_query(NarrCb.filter(F.action == "channel_toggle"), NarrativeFSM.choosing_channels)
async def cb_narr_channel_toggle(
    callback: CallbackQuery, callback_data: NarrCb, state: FSMContext, pool: asyncpg.Pool
) -> None:
    await safe_answer(callback)
    data = await state.get_data()
    selected: list[int] = data.get("selected_channels", [])
    channel_id = callback_data.campaign_id  # repurposed field

    if channel_id in selected:
        selected.remove(channel_id)
    else:
        selected.append(channel_id)
    await state.update_data(selected_channels=selected)

    # Перестраиваем клавиатуру
    channels = await _get_user_channels(pool, callback.from_user.id)
    kb = InlineKeyboardBuilder()
    for ch in channels[:20]:
        ch_id = ch.get("channel_id", 0)
        title = ch.get("title") or ch.get("username") or f"id{ch_id}"
        mark = "✅" if ch_id in selected else "⬜"
        kb.button(
            text=f"{mark} {html.escape(title[:30])}",
            callback_data=NarrCb(action="channel_toggle", campaign_id=ch_id),
        )

    cnt = len(selected)
    label = f"✅ Выбрано ({cnt}) → Далее" if cnt > 0 else "⬜ Выберите каналы"
    kb.button(text=label, callback_data=NarrCb(action="type_pick"))
    kb.button(text="❌ Отмена", callback_data=NarrCb(action="menu"))
    kb.adjust(1)

    await _edit(
        callback,
        f"<b>Шаг 3/5 — Выбор каналов</b>\n\n"
        f"Выбрано: <b>{cnt}</b> {plural(cnt, 'канал', 'канала', 'каналов')}\n\n"
        "Каждый канал получит уникальный пост с разным углом подачи.\n"
        "<i>Рекомендуется: 3–6 каналов</i>",
        kb.as_markup(),
    )


# ── Create — Step 4: Campaign type ────────────────────────────────────────────


@router.callback_query(NarrCb.filter(F.action == "channels_back"))
async def cb_narr_channels_back(
    callback: CallbackQuery, state: FSMContext, pool: asyncpg.Pool
) -> None:
    """Back navigation to channel selection step, preserving FSM data."""
    await safe_answer(callback)
    data = await state.get_data()
    selected: list[int] = data.get("selected_channels", [])

    await state.set_state(NarrativeFSM.choosing_channels)

    channels = await _get_user_channels(pool, callback.from_user.id)
    kb = InlineKeyboardBuilder()
    for ch in channels[:20]:
        ch_id = ch.get("channel_id", 0)
        title = ch.get("title") or ch.get("username") or f"id{ch_id}"
        mark = "✅" if ch_id in selected else "⬜"
        kb.button(
            text=f"{mark} {html.escape(title[:30])}",
            callback_data=NarrCb(action="channel_toggle", campaign_id=ch_id),
        )
    cnt = len(selected)
    label = f"✅ Выбрано ({cnt}) → Далее" if cnt > 0 else "⬜ Выберите каналы"
    kb.button(text=label, callback_data=NarrCb(action="type_pick"))
    kb.button(text="❌ Отмена", callback_data=NarrCb(action="menu"))
    kb.adjust(1)

    await _edit(
        callback,
        f"<b>Шаг 3/5 — Выбор каналов</b>\n\n"
        f"Выбрано: <b>{cnt}</b> {plural(cnt, 'канал', 'канала', 'каналов')}\n\n"
        "Каждый канал получит уникальный пост с разным углом подачи.\n"
        "<i>Рекомендуется: 3–6 каналов</i>",
        kb.as_markup(),
    )


@router.callback_query(NarrCb.filter(F.action == "type_pick"))
async def cb_narr_type_pick(
    callback: CallbackQuery, state: FSMContext
) -> None:
    await safe_answer(callback)
    data = await state.get_data()
    selected = data.get("selected_channels", [])

    if not selected:
        await callback.answer("⚠️ Выберите хотя бы один канал!", show_alert=True)
        return

    await state.set_state(NarrativeFSM.choosing_type)

    kb = InlineKeyboardBuilder()
    for ctype in ["trend", "launch", "awareness", "counter"]:
        label = _TYPE_LABELS[ctype]
        kb.button(
            text=label,
            callback_data=NarrCb(action=f"set_type_{ctype}"),
        )
    kb.button(text="◀️ Назад", callback_data=NarrCb(action="channels_back"))
    kb.adjust(1)

    await _edit(
        callback,
        f"<b>Шаг 4/5 — Тип кампании</b>\n\n"
        f"Каналов в кампании: <b>{len(selected)}</b>\n\n"
        "Выберите тип кампании:\n\n"
        "🌊 <b>Тренд</b> — создаём органический тренд вокруг темы\n"
        "🚀 <b>Запуск</b> — анонсируем новый продукт/событие\n"
        "📢 <b>Осведомлённость</b> — повышаем осведомлённость\n"
        "⚔️ <b>Контр-нарратив</b> — альтернативный взгляд",
        kb.as_markup(),
    )


@router.callback_query(NarrCb.filter(F.action.startswith("set_type_")))
async def cb_narr_set_type(
    callback: CallbackQuery, callback_data: NarrCb, state: FSMContext
) -> None:
    await safe_answer(callback)
    ctype = callback_data.action.replace("set_type_", "")
    if ctype not in _TYPE_LABELS:
        await callback.answer("⚠️ Кнопка устарела. Откройте раздел заново.", show_alert=True)
        return

    await state.update_data(campaign_type=ctype)
    await state.set_state(NarrativeFSM.choosing_spread)

    kb = InlineKeyboardBuilder()
    for h in _SPREAD_OPTIONS:
        kb.button(
            text=f"⏱ {h} ч",
            callback_data=NarrCb(action=f"set_spread_{h}"),
        )
    kb.button(text="◀️ Назад", callback_data=NarrCb(action="type_pick"))
    kb.adjust(3)

    await _edit(
        callback,
        f"<b>Шаг 5/5 — Интервал распространения</b>\n\n"
        f"Тип: <b>{_TYPE_LABELS.get(ctype, ctype)}</b>\n\n"
        "За сколько часов публиковать все посты?\n"
        "Посты распределятся равномерно по выбранному времени.\n\n"
        "<i>Рекомендуется: 3–6 часов для органичного тренда</i>",
        kb.as_markup(),
    )


# ── Create — Step 5: Spread hours → Preview ───────────────────────────────────


@router.callback_query(NarrCb.filter(F.action.startswith("set_spread_")))
async def cb_narr_set_spread(
    callback: CallbackQuery, callback_data: NarrCb, state: FSMContext, pool: asyncpg.Pool
) -> None:
    await _narrative_privacy_refusal(callback)


async def _narrative_privacy_refusal(callback: CallbackQuery) -> None:
    # Retain the user's draft. Do not look up a provider or generate placeholders.
    await safe_answer(callback)
    kb = InlineKeyboardBuilder()
    kb.button(text="◀️ В меню", callback_data=NarrCb(action="menu"))
    await _edit(callback, "⚠️ " + html.escape(narrative_engine.privacy_reason()), kb.as_markup())


@router.callback_query(NarrCb.filter(F.action == "launch"))
async def cb_narr_launch(
    callback: CallbackQuery, state: FSMContext, pool: asyncpg.Pool
) -> None:
    # Old in-flight confirmation cannot launch automatic generation or scheduling.
    await _narrative_privacy_refusal(callback)


# ── Detail ────────────────────────────────────────────────────────────────────


@router.callback_query(NarrCb.filter(F.action == "detail"))
async def cb_narr_detail(
    callback: CallbackQuery, callback_data: NarrCb, pool: asyncpg.Pool
) -> None:
    await safe_answer(callback)
    campaign_id = callback_data.campaign_id
    owner_id = callback.from_user.id

    campaign = await narrative_engine.get_campaign(pool, campaign_id, owner_id)
    if not campaign:
        await callback.answer("Кампания не найдена", show_alert=True)
        return

    status_data = await narrative_engine.get_campaign_status(pool, campaign_id)
    posts = status_data.get("posts", [])
    published = status_data.get("published", 0)
    total = status_data.get("total", 0)
    pct = status_data.get("progress_pct", 0)

    status = campaign["status"]
    status_icon = _STATUS_ICONS.get(status, "❓")
    status_label = _STATUS_LABELS.get(status, status)
    ctype_label = _TYPE_LABELS.get(campaign["campaign_type"], campaign["campaign_type"])

    # Прогресс-бар
    filled = int(pct / 100 * 10)
    bar = "█" * filled + "░" * (10 - filled)
    progress_str = f"[{bar}] {published}/{total} ({pct}%)"

    lines = [
        f"{status_icon} <b>Кампания #{campaign_id}</b>\n",
        f"📌 <b>Тема:</b> {html.escape(campaign['topic'])}",
        f"🏷 <b>Тип:</b> {ctype_label}",
        f"⏱ <b>Интервал:</b> {campaign['spread_hours']} ч",
        f"📊 <b>Статус:</b> {status_label}",
        f"📈 <b>Прогресс:</b> {progress_str}",
        f"🕐 <b>Создана:</b> {_format_dt(campaign.get('created_at'))}",
    ]

    if campaign.get("started_at"):
        lines.append(f"▶️ <b>Старт:</b> {_format_dt(campaign.get('started_at'))}")
    if campaign.get("completed_at"):
        lines.append(f"✅ <b>Завершена:</b> {_format_dt(campaign.get('completed_at'))}")

    lines.append("\n<b>Посты:</b>")
    for p in posts:
        post_status = _POST_STATUS_ICONS.get(p["status"], "❓")
        angle_icon = _ANGLE_ICONS.get(p.get("angle", ""), "📝")
        angle_name = narrative_engine._ANGLE_LABELS.get(p.get("angle", ""), p.get("angle", ""))
        channel = html.escape((p["channel_username"] or "").lstrip("@")[:20])
        sched = _format_dt(p.get("scheduled_at"))
        pub = _format_dt(p.get("published_at"))
        time_str = f"опубл. {pub}" if p["status"] == "published" else f"план. {sched}"
        lines.append(
            f"{post_status} {angle_icon} <b>{channel}</b> — {angle_name} [{time_str}]"
        )
        if p.get("error_text") and p["status"] == "failed":
            err = html.escape(p["error_text"][:80])
            lines.append(f"   ⚠️ <i>{err}</i>")

    text = "\n".join(lines)
    if len(text) > 3800:
        text = text[:3800] + "\n<i>... (обрезано)</i>"

    kb = InlineKeyboardBuilder()

    if status == "active":
        kb.button(text="⏸ Пауза", callback_data=NarrCb(action="pause", campaign_id=campaign_id))
    elif status == "paused":
        kb.button(text="▶️ Возобновить", callback_data=NarrCb(action="resume", campaign_id=campaign_id))

    if status in ("active", "paused", "draft"):
        kb.button(text="🚫 Отменить", callback_data=NarrCb(action="confirm_cancel", campaign_id=campaign_id))

    kb.button(text="👁 Предпросмотр постов", callback_data=NarrCb(action="preview", campaign_id=campaign_id))
    kb.button(text="◀️ К кампаниям", callback_data=NarrCb(action="menu"))
    kb.adjust(1)

    await _edit(callback, text, kb.as_markup())


# ── Preview all posts ─────────────────────────────────────────────────────────


@router.callback_query(NarrCb.filter(F.action == "preview"))
async def cb_narr_preview(
    callback: CallbackQuery, callback_data: NarrCb, pool: asyncpg.Pool
) -> None:
    await safe_answer(callback)
    campaign_id = callback_data.campaign_id
    owner_id = callback.from_user.id

    campaign = await narrative_engine.get_campaign(pool, campaign_id, owner_id)
    if not campaign:
        await callback.answer("Кампания не найдена", show_alert=True)
        return

    posts = await narrative_engine.get_campaign_posts(pool, campaign_id)

    lines = [f"👁 <b>Посты кампании #{campaign_id}</b>\n<b>{html.escape(campaign['topic'])}</b>\n"]
    for i, p in enumerate(posts):
        angle_icon = _ANGLE_ICONS.get(p.get("angle", ""), "📝")
        angle_name = narrative_engine._ANGLE_LABELS.get(p.get("angle", ""), "")
        post_status = _POST_STATUS_ICONS.get(p["status"], "❓")
        channel = html.escape((p["channel_username"] or "").lstrip("@")[:25])
        content = (p.get("content") or "").replace("<", "&lt;").replace(">", "&gt;")
        lines.append(
            f"\n{post_status} <b>{i+1}. {channel}</b> — {angle_icon} {angle_name}\n"
            f"<i>{content[:300]}{'...' if len(content) > 300 else ''}</i>"
        )

    text = "\n".join(lines)
    if len(text) > 3800:
        text = text[:3800] + "\n\n<i>... (предпросмотр обрезан)</i>"

    kb = InlineKeyboardBuilder()
    kb.button(text="◀️ Назад", callback_data=NarrCb(action="detail", campaign_id=campaign_id))

    await _edit(callback, text, kb.as_markup())


# ── Pause / Resume / Cancel ───────────────────────────────────────────────────


@router.callback_query(NarrCb.filter(F.action == "pause"))
async def cb_narr_pause(
    callback: CallbackQuery, callback_data: NarrCb, pool: asyncpg.Pool
) -> None:
    campaign_id = callback_data.campaign_id
    ok = await narrative_engine.pause_campaign(pool, campaign_id, callback.from_user.id)
    if ok:
        await callback.answer("⏸ Кампания поставлена на паузу")
    else:
        await callback.answer("⚠️ Не удалось поставить на паузу", show_alert=True)
    # Обновляем детали
    from aiogram.filters.callback_data import CallbackData as _CD
    fake = NarrCb(action="detail", campaign_id=campaign_id)
    await cb_narr_detail(callback, fake, pool)


@router.callback_query(NarrCb.filter(F.action == "resume"))
async def cb_narr_resume(
    callback: CallbackQuery, callback_data: NarrCb, pool: asyncpg.Pool
) -> None:
    campaign_id = callback_data.campaign_id
    ok = await narrative_engine.resume_campaign(pool, campaign_id, callback.from_user.id)
    if ok:
        await callback.answer("▶️ Кампания возобновлена")
    else:
        await callback.answer("⚠️ Не удалось возобновить", show_alert=True)
    fake = NarrCb(action="detail", campaign_id=campaign_id)
    await cb_narr_detail(callback, fake, pool)


@router.callback_query(NarrCb.filter(F.action == "confirm_cancel"))
async def cb_narr_confirm_cancel(
    callback: CallbackQuery, callback_data: NarrCb, pool: asyncpg.Pool
) -> None:
    await safe_answer(callback)
    campaign_id = callback_data.campaign_id

    kb = InlineKeyboardBuilder()
    kb.button(text="🚫 Да, отменить", callback_data=NarrCb(action="cancel", campaign_id=campaign_id))
    kb.button(text="◀️ Нет, назад", callback_data=NarrCb(action="detail", campaign_id=campaign_id))
    kb.adjust(1)

    await _edit(
        callback,
        f"⚠️ <b>Отменить кампанию #{campaign_id}?</b>\n\n"
        "Все неопубликованные посты будут отменены.\n"
        "Это действие нельзя отменить.",
        kb.as_markup(),
    )


@router.callback_query(NarrCb.filter(F.action == "cancel"))
async def cb_narr_cancel(
    callback: CallbackQuery, callback_data: NarrCb, pool: asyncpg.Pool
) -> None:
    campaign_id = callback_data.campaign_id
    ok = await narrative_engine.cancel_campaign(pool, campaign_id, callback.from_user.id)
    if ok:
        await callback.answer("🚫 Кампания отменена")
    else:
        await callback.answer("⚠️ Не удалось отменить", show_alert=True)
        return

    kb = InlineKeyboardBuilder()
    kb.button(text="◀️ К кампаниям", callback_data=NarrCb(action="menu"))

    await _edit(
        callback,
        f"🚫 <b>Кампания #{campaign_id} отменена.</b>\n\n"
        "Все запланированные посты были отменены.",
        kb.as_markup(),
    )
