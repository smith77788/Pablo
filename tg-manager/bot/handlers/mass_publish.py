"""Mass Publishing wizard.

Sends a post to multiple Telegram channels at once:
  - All channels across all active accounts
  - Filtered by specific account
  - Configurable delay between posts (5s / 30s / 60s)
  - Dry-run mode (count only, no actual send)
  - Publication history from operation_queue table

Entry point: MassPubCb(action="menu")
"""

from __future__ import annotations

import asyncio
import html
import logging

import asyncpg
from aiogram import F, Router
from bot.utils.subscription import locked_text
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

from bot.utils.picker_cap import cap_slice as _cap, cap_note_button as _cap_note
from bot.callbacks import MassPubCb, BmCb, MassOpCb
from bot.states import MassPublishFSM2
from bot.utils.op_helpers import (
    _acc_label,
    _get_active_accounts,
    _format_duration,
    _progress_text as _progress_text_base,
)
from services.logger import log_exc_swallow
from bot.utils.op_helpers import safe_answer
from bot.utils.template_validator import (
    auto_fillable_placeholders,
    replace_placeholders,
    unresolved_placeholders_warning,
)

log = logging.getLogger(__name__)
from bot.utils.owner_error import owner_error  # noqa: E402
from bot.utils.op_helpers import no_accounts_kb
from bot.utils.op_helpers import cancel_kb

router = Router()

_STARTER = "starter"

# Timing options: label → delay in seconds
_TIMING_OPTIONS = {
    "delay_5s": ("⚡ 5 сек (быстро)", 5),
    "delay_30s": ("🛡️ 30 сек (безопасно)", 30),
    "delay_60s": ("🐌 60 сек (осторожно)", 60),
    "delay_smart": ("🧠 Умный (30-90 сек)", -1),  # -1 = random
}


# ── Helpers ────────────────────────────────────────────────────────────────


def _back_menu_kb() -> InlineKeyboardBuilder:
    kb = InlineKeyboardBuilder()
    kb.button(text="◀️ Назад", callback_data=MassPubCb(action="menu"))
    return kb


# ── Main menu ──────────────────────────────────────────────────────────────


def _main_menu_kb() -> InlineKeyboardBuilder:
    kb = InlineKeyboardBuilder()
    kb.button(
        text="📢 Все каналы", callback_data=MassPubCb(action="start", target_type="all")
    )
    kb.button(
        text="👤 По аккаунту",
        callback_data=MassPubCb(action="start", target_type="account"),
    )
    kb.button(text="🔍 Сухой прогон", callback_data=MassPubCb(action="dry_run"))
    kb.button(text="📋 История", callback_data=MassPubCb(action="history"))
    kb.button(text="◀️ Назад", callback_data=BmCb(action="operations"))
    kb.adjust(2, 2, 1)
    return kb


@router.callback_query(MassPubCb.filter(F.action == "menu"))
async def cb_mpub_menu(callback: CallbackQuery) -> None:
    await safe_answer(callback)
    await callback.message.edit_text(
        "📤 <b>Публикация / рассылка — один пост во все каналы</b>\n\n"
        "Отправляет один пост одновременно во все ваши каналы.\n\n"
        "📢 <b>Все каналы</b> — опубликовать во все каналы всех аккаунтов\n"
        "👤 <b>По аккаунту</b> — выбрать конкретный аккаунт\n"
        "🔍 <b>Сухой прогон</b> — посчитать каналы без реальной отправки\n"
        "📋 <b>История</b> — прошлые публикации\n\n"
        "<i>💡 Сначала импортируйте каналы через "
        "«📡 Каналы → 📥 Импорт из Telegram»</i>",
        parse_mode="HTML",
        reply_markup=_main_menu_kb().as_markup(),
    )


@router.callback_query(MassPubCb.filter(F.action == "back_to_factory"))
async def cb_mpub_back_factory(callback: CallbackQuery) -> None:
    await safe_answer(callback)
    from bot.callbacks import ChanFactCb

    kb = InlineKeyboardBuilder()
    kb.button(text="📡 Фабрика каналов", callback_data=ChanFactCb(action="menu"))
    await callback.message.edit_text(
        "◀️ Вернитесь в фабрику каналов или воспользуйтесь /ops",
        parse_mode="HTML",
        reply_markup=kb.as_markup(),
    )


# ══════════════════════════════════════════════════════════════════════════
# MAIN FLOW: start (all | account)
# ══════════════════════════════════════════════════════════════════════════


@router.callback_query(MassPubCb.filter(F.action == "start"))
async def cb_mpub_start(
    callback: CallbackQuery,
    callback_data: MassPubCb,
    pool: asyncpg.Pool,
    state: FSMContext,
) -> None:
    await safe_answer(callback)
    from bot.utils.subscription import require_plan

    if not await require_plan(pool, callback.from_user.id, _STARTER):
        await callback.message.edit_text(
            locked_text("Публикация / рассылка", _STARTER),
            parse_mode="HTML",
            reply_markup=_back_menu_kb().as_markup(),
        )
        return

    target_type = callback_data.target_type or ""

    # Check for template prefill from asset_templates apply
    sd = await state.get_data()
    prefill = sd.get("tpl_prefill") or {}
    prefill_text = (prefill.get("text") or "").strip() if isinstance(prefill, dict) else ""
    # {{DATE}}/{{DATE_SHORT}} не зависят от канала — подставляем сразу. Остальные
    # (CITY/COUNTRY/USERNAME/CHANNEL/BOT_NAME — см. asset_templates.py) здесь
    # подставить некем: у публикации в каналы нет получателя-пользователя. Раньше
    # молча уходило в канал буквально как "{{CITY}}" — теперь хотя бы предупреждаем
    # на экране подтверждения (см. unresolved_placeholders_warning ниже).
    if prefill_text:
        prefill_text = replace_placeholders(prefill_text, auto_fillable_placeholders())

    if target_type == "all":
        # Skip account selection — use all active accounts
        accounts = await _get_active_accounts(pool, callback.from_user.id)
        if not accounts:
            await state.clear()
            await callback.message.edit_text(
                "⚠️ Нет активных аккаунтов. Подключите через /accounts",
                parse_mode="HTML",
                reply_markup=no_accounts_kb(back=MassPubCb(action="menu")),
            )
            return
        await state.update_data(
            target_type="all",
            target_acc_ids=[a["id"] for a in accounts],
            dry_run=False,
            tpl_prefill=None,
        )
        if prefill_text:
            # Auto-inject text from template, skip text input step
            await state.update_data(post_text=prefill_text)
            await state.set_state(MassPublishFSM2.choosing_timing)
            kb = InlineKeyboardBuilder()
            for key, (label, _) in _TIMING_OPTIONS.items():
                kb.button(text=label, callback_data=MassPubCb(action=f"timing_{key}"))
            kb.button(text="❌ Отмена", callback_data=MassPubCb(action="menu"))
            kb.adjust(2, 2, 1)
            preview = prefill_text[:200] + ("…" if len(prefill_text) > 200 else "")
            await callback.message.edit_text(
                f"📝 <b>Текст из шаблона:</b>\n<i>{preview}</i>\n\n"
                "⏱️ <b>Задержка между постами:</b>",
                parse_mode="HTML",
                reply_markup=kb.as_markup(),
            )
        else:
            await state.set_state(MassPublishFSM2.waiting_text)
            await _ask_post_text(callback, edit=True)

    else:
        # Show account picker
        accounts = await _get_active_accounts(pool, callback.from_user.id)
        if not accounts:
            await callback.message.edit_text(
                "⚠️ Нет активных аккаунтов.",
                parse_mode="HTML",
                reply_markup=no_accounts_kb(back=MassPubCb(action="menu")),
            )
            return
        kb = InlineKeyboardBuilder()
        _shown = _cap(accounts)
        for acc in _shown:
            kb.button(
                text=_acc_label(acc),
                callback_data=MassPubCb(action="pick_account", target_id=acc["id"]),
            )
        _cap_note(kb, accounts, _shown, what="acc")
        kb.button(text="◀️ Назад", callback_data=MassPubCb(action="menu"))
        kb.adjust(1)
        await state.set_state(MassPublishFSM2.choosing_target)
        await state.update_data(target_type="account", dry_run=False, tpl_prefill=None)
        await callback.message.edit_text(
            "👤 <b>Выберите аккаунт</b>\n\nПубликация будет только в каналы этого аккаунта:",
            parse_mode="HTML",
            reply_markup=kb.as_markup(),
        )


@router.callback_query(MassPubCb.filter(F.action == "pick_account"))
async def cb_mpub_pick_account(
    callback: CallbackQuery, callback_data: MassPubCb, state: FSMContext
) -> None:
    await safe_answer(callback)
    sd = await state.get_data()
    prefill = sd.get("tpl_prefill") or {}
    prefill_text = (prefill.get("text") or "").strip() if isinstance(prefill, dict) else ""
    # {{DATE}}/{{DATE_SHORT}} не зависят от канала — подставляем сразу. Остальные
    # (CITY/COUNTRY/USERNAME/CHANNEL/BOT_NAME — см. asset_templates.py) здесь
    # подставить некем: у публикации в каналы нет получателя-пользователя. Раньше
    # молча уходило в канал буквально как "{{CITY}}" — теперь хотя бы предупреждаем
    # на экране подтверждения (см. unresolved_placeholders_warning ниже).
    if prefill_text:
        prefill_text = replace_placeholders(prefill_text, auto_fillable_placeholders())

    await state.update_data(target_acc_ids=[callback_data.target_id], tpl_prefill=None)

    if prefill_text:
        await state.update_data(post_text=prefill_text)
        await state.set_state(MassPublishFSM2.choosing_timing)
        kb = InlineKeyboardBuilder()
        for key, (label, _) in _TIMING_OPTIONS.items():
            kb.button(text=label, callback_data=MassPubCb(action=f"timing_{key}"))
        kb.button(text="❌ Отмена", callback_data=MassPubCb(action="menu"))
        kb.adjust(2, 2, 1)
        preview = prefill_text[:200] + ("…" if len(prefill_text) > 200 else "")
        await callback.message.edit_text(
            f"📝 <b>Текст из шаблона:</b>\n<i>{preview}</i>\n\n"
            "⏱️ <b>Задержка между постами:</b>",
            parse_mode="HTML",
            reply_markup=kb.as_markup(),
        )
    else:
        await state.set_state(MassPublishFSM2.waiting_text)
        await _ask_post_text(callback, edit=True)


async def _ask_post_text(event, edit: bool = True) -> None:
    kb = InlineKeyboardBuilder()
    kb.button(text="❌ Отмена", callback_data=MassPubCb(action="menu"))
    text = (
        "📝 <b>Текст поста</b>\n\n"
        "Введите текст публикации или отправьте медиа (фото/видео/документ) с подписью.\n"
        "Готовый пост из PostBot: <code>@PostBot код</code>.\n"
        "Поддерживается HTML: <code>&lt;b&gt;</code>, <code>&lt;i&gt;</code>, <code>&lt;code&gt;</code>"
    )
    markup = kb.as_markup()
    if hasattr(event, "message"):
        if edit:
            try:
                await event.message.edit_text(
                    text, parse_mode="HTML", reply_markup=markup
                )
                return
            except Exception:
                log_exc_swallow(log, "сбой edit_text в _ask_post_text")
        await event.message.answer(text, parse_mode="HTML", reply_markup=markup)
    else:
        await event.answer(text, parse_mode="HTML", reply_markup=markup)


@router.message(MassPublishFSM2.waiting_text)
async def fsm_mpub_text(message: Message, state: FSMContext) -> None:
    # Accept text message or media message with optional caption
    text = (message.text or message.caption or "").strip()

    # Extract media info if any (photo, video, animation, document)
    media_file_id: str | None = None
    media_type: str | None = None
    if message.photo:
        media_file_id = message.photo[-1].file_id
        media_type = "photo"
    elif message.video:
        media_file_id = message.video.file_id
        media_type = "video"
    elif message.animation:
        media_file_id = message.animation.file_id
        media_type = "animation"
    elif message.document:
        media_file_id = message.document.file_id
        media_type = "document"

    if not text and not media_file_id:
        await message.answer("⚠️ Введите текст поста или отправьте медиа с подписью:", reply_markup=cancel_kb())
        return

    from services import postbot
    postbot_reference = postbot.parse_reference(text)
    if postbot.has_explicit_intent(text) and not postbot_reference:
        await message.answer(
            "⚠️ Неверный формат: укажите @PostBot и один код публикации",
            reply_markup=_back_menu_kb().as_markup(),
        )
        return
    if postbot_reference and media_file_id:
        await message.answer(
            "⚠️ PostBot-публикация уже содержит свои вложения. "
            "Отправьте только строку <code>@PostBot код</code>",
            parse_mode="HTML",
            reply_markup=_back_menu_kb().as_markup(),
        )
        return

    text = replace_placeholders(text, auto_fillable_placeholders())

    await state.update_data(
        post_text=text,
        media_file_id=media_file_id,
        media_type=media_type,
    )
    await state.set_state(MassPublishFSM2.choosing_timing)
    kb = InlineKeyboardBuilder()
    for key, (label, _) in _TIMING_OPTIONS.items():
        kb.button(text=label, callback_data=MassPubCb(action=f"timing_{key}"))
    kb.button(text="❌ Отмена", callback_data=MassPubCb(action="menu"))
    kb.adjust(2, 2, 1)
    media_hint = " + медиа" if media_file_id else ""
    await message.answer(
        f"✅ Текст{media_hint} принят.\n\n"
        "⏱️ <b>Задержка между постами:</b>\n\n"
        "• <b>5 сек</b> — быстро, риск флуд-бана при большом кол-ве\n"
        "• <b>30 сек</b> — рекомендуется для большинства случаев\n"
        "• <b>60 сек</b> — максимально безопасно\n"
        "• <b>Умный</b> — случайно 30-90 сек, имитирует человека",
        parse_mode="HTML",
        reply_markup=kb.as_markup(),
    )


@router.callback_query(MassPubCb.filter(F.action.startswith("timing_")))
async def cb_mpub_timing(
    callback: CallbackQuery,
    callback_data: MassPubCb,
    pool: asyncpg.Pool,
    state: FSMContext,
) -> None:
    await safe_answer(callback)
    # Extract timing key from action: "timing_delay_5s" → "delay_5s"
    timing_key = callback_data.action[len("timing_") :]
    delay_s = _TIMING_OPTIONS.get(timing_key, ("", 30))[1]
    await state.update_data(timing_key=timing_key, delay_s=delay_s)
    await state.set_state(MassPublishFSM2.previewing)
    await _show_preview(callback, state, pool)


async def _show_preview(
    callback: CallbackQuery, state: FSMContext, pool: asyncpg.Pool
) -> None:
    data = await state.get_data()
    acc_ids: list[int] = data.get("target_acc_ids", [])
    delay_s: int = data.get("delay_s", 30)
    post_text: str = data.get("post_text", "")
    dry_run: bool = data.get("dry_run", False)
    media_file_id: str | None = data.get("media_file_id")
    media_type: str | None = data.get("media_type")

    # Count total channels from DB (fast, no Telegram connections)
    try:
        channel_counts = await pool.fetch(
            "SELECT acc_id, COUNT(*) AS cnt FROM managed_channels "
            "WHERE owner_id=$1 AND acc_id = ANY($2::bigint[]) "
            "GROUP BY acc_id",
            callback.from_user.id,
            acc_ids,
        )
    except Exception as e:
        log.warning('handler error in _show_preview: %s', e)
        channel_counts = []
    total_channels = sum(r["cnt"] for r in channel_counts)
    acc_count = len(channel_counts)

    effective_delay = 60 if delay_s < 0 else delay_s  # smart = ~60s avg
    estimated_s = total_channels * effective_delay
    timing_label = _TIMING_OPTIONS.get(
        data.get("timing_key", "delay_30s"), ("30с", 30)
    )[0]

    # Truncate post text for preview and escape HTML chars for bot UI display
    preview_text = html.escape(post_text[:300]) + ("..." if len(post_text) > 300 else "")

    channels_hint = (
        "\n⚠️ <i>Каналы не найдены в БД. Импортируйте их через «📡 Каналы → 📥 Импорт».</i>"
        if total_channels == 0
        else ""
    )
    dry_run_banner = (
        "\n\n⚠️ <b>Сухой прогон — реальная публикация НЕ выполнится.</b>\n"
        "<i>Это только предпросмотр: каналы посчитаны, пост НЕ отправлен.</i>"
        if dry_run
        else ""
    )

    # Intelligence block
    intel_text = ""
    if not dry_run:
        try:
            from services import intelligence_engine

            intel = await intelligence_engine.get_pre_launch_intelligence(
                pool,
                callback.from_user.id,
                "mass_publish",
                total_channels or 1,
                account_ids=acc_ids if acc_ids else None,
            )
            intel_text = "\n\n" + intelligence_engine.format_pre_launch_block(intel)
        except Exception as e:
            log.warning('handler error in _show_preview: %s', e)
            intel_text = ""

    # Редакционная подсказка (Virtual Channel Administrator): сравнить пост с
    # недавними постами владельца и правилами бренда. Это СОВЕТ на подтверждении,
    # а не блокировка — кнопку «Запустить» не трогаем. Fail-soft: сбой → без блока.
    editorial_text = ""
    if not dry_run:
        try:
            from services import editorial_review

            _verdict = await editorial_review.review_draft(
                pool, callback.from_user.id, post_text,
            )
            editorial_text = editorial_review.format_advisory(_verdict)
        except Exception as e:
            log.warning("mass_publish editorial advisory failed: %s", e)
            editorial_text = ""

    media_hint = f"\nМедиа: 🖼 {media_type}" if media_file_id and media_type else ""
    _warn = unresolved_placeholders_warning(post_text)
    warn_line = f"\n{_warn}" if _warn else ""
    preview_msg = (
        f"🔍 <b>{'Сухой прогон' if dry_run else 'Предпросмотр публикации'}</b>\n\n"
        f"Каналов в БД: <b>{total_channels}</b> (из {acc_count} аккаунт{'а' if acc_count in (2, 3, 4) else 'ов' if acc_count != 1 else 'а'}){channels_hint}\n"
        f"Задержка: <b>{timing_label}</b>{media_hint}\n"
        f"Расчётное время: ~{_format_duration(estimated_s)}\n\n"
        f"Текст поста:\n"
        f"———\n"
        f"{preview_text}\n"
        f"———"
        f"{warn_line}"
        f"{dry_run_banner}"
        f"{intel_text}"
        f"{editorial_text}"
    )

    kb = InlineKeyboardBuilder()
    if not dry_run and total_channels > 0:
        kb.button(text="✅ Запустить", callback_data=MassPubCb(action="confirm_send"))
        kb.button(text="🕐 Запланировать", callback_data=MassPubCb(action="schedule_start"))
        kb.button(text="❌ Отмена", callback_data=MassPubCb(action="menu"))
    elif not dry_run and total_channels == 0:
        # Нет каналов — не даём запустить пустую операцию (0/0), ведём на импорт
        from bot.callbacks import ChanFactCb

        kb.button(text="📥 Импортировать каналы", callback_data=ChanFactCb(action="import"))
        kb.button(text="◀️ В меню публикации", callback_data=MassPubCb(action="menu"))
    else:
        kb.button(text="◀️ В меню публикации", callback_data=MassPubCb(action="menu"))
    kb.adjust(1)

    await state.set_state(MassPublishFSM2.confirming)
    try:
        await callback.message.edit_text(
            preview_msg, parse_mode="HTML", reply_markup=kb.as_markup()
        )
    except Exception as _e:
        _es = str(_e).lower()
        if "message is not modified" in _es:
            pass
        elif "message to edit not found" in _es or "message can't be edited" in _es:
            await callback.message.answer(preview_msg, parse_mode="HTML", reply_markup=kb.as_markup())
        else:
            log.warning("mass_publish preview edit error: %s", _e)


async def _enqueue_mass_publish(
    pool: asyncpg.Pool, uid: int, data: dict, scheduled_for: str | None = None
) -> tuple[int, int, str | None, str | None]:
    """Общая постановка mass_publish (немедленно или отложенно). Возвращает
    (op_id, total_channels, media_type, media_file_id). scheduled_for — ISO-строка
    (op_worker уважает scheduled_for); None → немедленно."""
    acc_ids: list[int] = data.get("target_acc_ids", [])
    delay_s: int = data.get("delay_s", 30)
    post_text: str = data.get("post_text", "")
    media_file_id: str | None = data.get("media_file_id")
    media_type: str | None = data.get("media_type")

    total_channels = 0
    try:
        row = await pool.fetchrow(
            "SELECT COUNT(*) AS cnt FROM managed_channels "
            "WHERE owner_id=$1 AND acc_id = ANY($2::bigint[])",
            uid, acc_ids,
        )
        total_channels = row["cnt"] if row else 0
    except Exception as e:
        log.warning('handler error in _enqueue_mass_publish: %s', e)

    from services import operation_bus

    op_params: dict = {
        "text": post_text,
        "delay_seconds": delay_s,
        "account_ids": acc_ids,
    }
    if media_file_id and media_type:
        op_params["media_file_id"] = media_file_id
        op_params["media_type"] = media_type

    op_id = await operation_bus.submit(
        pool, uid, "mass_publish", op_params,
        total_items=total_channels, scheduled_for=scheduled_for,
    )
    return op_id, total_channels, media_type, media_file_id


@router.callback_query(MassPubCb.filter(F.action == "confirm_send"))
async def cb_mpub_confirm_send(
    callback: CallbackQuery, state: FSMContext, pool: asyncpg.Pool
) -> None:
    await callback.answer("⏳ Ставлю в очередь...")
    data = await state.get_data()
    await state.clear()

    try:
        op_id, total_channels, media_type, media_file_id = await _enqueue_mass_publish(
            pool, callback.from_user.id, data
        )
        media_note = f"\nМедиа: 🖼 {media_type}" if media_file_id and media_type else ""
        await callback.message.edit_text(
            f"📤 <b>Публикация поставлена в очередь</b>\n\n"
            f"Каналов для публикации: <b>{total_channels}</b>{media_note}\n"
            f"ID операции: <code>#{op_id}</code>\n\n"
            f"Вы получите уведомление по мере выполнения.\n"
            f"<i>Управление очередью: /ops → 📋 Очередь</i>",
            parse_mode="HTML",
            reply_markup=_back_menu_kb().as_markup(),
        )
    except Exception as exc:
        log.exception(
            "mass_publish submit error user=%s: %s", callback.from_user.id, exc
        )
        await callback.message.edit_text(
            f"⚠️ Ошибка постановки в очередь: {owner_error(exc)}",
            parse_mode="HTML",
            reply_markup=_back_menu_kb().as_markup(),
        )


@router.callback_query(MassPubCb.filter(F.action == "schedule_start"))
async def cb_mpub_schedule_start(
    callback: CallbackQuery, state: FSMContext, pool: asyncpg.Pool
) -> None:
    """Отложенный запуск публикации — запрашиваем дату/время (паритет с mini-app)."""
    await safe_answer(callback)
    await state.set_state(MassPublishFSM2.waiting_schedule)
    await callback.message.edit_text(
        "🕐 <b>Отложенная публикация</b>\n\n"
        "Введите дату и время запуска (UTC):\n"
        "<code>ДД.ММ.ГГГГ ЧЧ:ММ</code>  например <code>25.12.2026 18:30</code>",
        parse_mode="HTML",
        reply_markup=_back_menu_kb().as_markup(),
    )


@router.message(MassPublishFSM2.waiting_schedule, F.text)
async def msg_mpub_schedule_datetime(
    message: Message, state: FSMContext, pool: asyncpg.Pool
) -> None:
    from datetime import datetime, timezone

    raw = (message.text or "").strip()
    execute_at: datetime | None = None
    for fmt in ("%d.%m.%Y %H:%M", "%d.%m %H:%M"):
        try:
            dt = datetime.strptime(raw, fmt)
            if fmt == "%d.%m %H:%M":
                dt = dt.replace(year=datetime.now(timezone.utc).year)
            execute_at = dt
            break
        except ValueError:
            continue
    if not execute_at:
        await message.answer(
            "❌ Неверный формат. Пример: <code>25.12.2026 18:30</code>",
            parse_mode="HTML", reply_markup=_back_menu_kb().as_markup(),
        )
        return
    if execute_at <= datetime.now(timezone.utc).replace(tzinfo=None):
        await message.answer(
            "❌ Время запуска должно быть в будущем. Введите снова:",
            reply_markup=_back_menu_kb().as_markup(),
        )
        return

    data = await state.get_data()
    await state.clear()
    try:
        op_id, total_channels, media_type, media_file_id = await _enqueue_mass_publish(
            pool, message.from_user.id, data, scheduled_for=execute_at.isoformat()
        )
        media_note = f"\nМедиа: 🖼 {media_type}" if media_file_id and media_type else ""
        await message.answer(
            f"🕐 <b>Публикация запланирована</b>\n\n"
            f"Запуск: <b>{execute_at.strftime('%d.%m.%Y %H:%M')} UTC</b>\n"
            f"Каналов: <b>{total_channels}</b>{media_note}\n"
            f"ID операции: <code>#{op_id}</code>",
            parse_mode="HTML",
            reply_markup=_back_menu_kb().as_markup(),
        )
    except Exception as exc:
        log.exception("mass_publish schedule error user=%s: %s", message.from_user.id, exc)
        await message.answer(
            f"⚠️ Ошибка планирования: {owner_error(exc)}",
            parse_mode="HTML", reply_markup=_back_menu_kb().as_markup(),
        )


@router.callback_query(MassPubCb.filter(F.action == "retry_failed"))
async def cb_mpub_retry_failed(
    callback: CallbackQuery, callback_data: MassPubCb, pool: asyncpg.Pool
) -> None:
    """Повторить публикацию ТОЛЬКО в каналы, где предыдущая операция дала ошибку.

    Партиал-фейл → ретрай: берём исходный текст/медиа/аккаунты из операции и
    список упавших channel_id из operation_log, ставим новую mass_publish
    операцию, ограниченную этими каналами.
    """
    await callback.answer("⏳ Готовлю повтор...")
    import json as _json
    from services import operation_bus

    src_op_id = callback_data.target_id
    # 1) Исходная операция — параметры и владелец
    from services import op_status as _ost_reason
    op_row = await pool.fetchrow(
        f"SELECT params, status, {_ost_reason.sql_error_reason()} AS error_msg, "
        "(dead_letter_receipt_due_at IS NOT NULL AND result IS NULL) AS receipt_pending "
        "FROM operation_queue WHERE id=$1 AND owner_id=$2 AND op_type='mass_publish'",
        src_op_id, callback.from_user.id,
    )
    if not op_row:
        await callback.answer("Операция не найдена.", show_alert=True)
        return

    blocked = operation_bus.retry_stop_blocker(op_row) if op_row["status"] == "failed" else None
    if blocked:
        await callback.message.edit_text(
            blocked, reply_markup=_back_menu_kb().as_markup(),
        )
        return

    try:
        params = op_row["params"] if isinstance(op_row["params"], dict) else _json.loads(op_row["params"] or "{}")
    except (TypeError, ValueError):
        params = {}

    # 2) Упавшие каналы из operation_log (target = channel_id, только числовые).
    #
    # Канал, у которого есть ХОТЯ БЫ ОДНА успешная запись, исключается: он мог
    # упасть на одном аккаунте и пройти на резервном, либо пройти на повторном
    # прогоне этой же операции. Повторить такой канал — значит опубликовать в
    # него второй раз: мусор у подписчиков и сожжённый лимит аккаунта. Ровно это
    # правило уже действует в operation_bus.collect_failed_targets; здесь оно
    # отсутствовало, и ручной повтор дублировал публикации.
    # Служебные строки журнала отбрасывались ниже — разбором target в число.
    # Фильтр в самом запросе надёжнее: правило про них одно и живёт в
    # operation_bus, а не в двух местах по разным признакам.
    from services.operation_bus import REAL_TARGET_SQL

    log_rows = await pool.fetch(
        "SELECT target, status FROM operation_log "
        " WHERE op_id=$1 AND target IS NOT NULL AND status IN ('ok','error')"
        + REAL_TARGET_SQL,
        src_op_id,
    )

    def _chan_id(raw) -> int | None:
        t = (raw or "").strip()
        return int(t) if t.lstrip("-").isdigit() else None

    published: set[int] = set()
    failed_ids: list[int] = []
    for r in log_rows:
        cid = _chan_id(r["target"])
        if cid is None:
            continue
        if r["status"] == "ok":
            published.add(cid)
        elif cid not in failed_ids:
            failed_ids.append(cid)
    failed_ids = [c for c in failed_ids if c not in published]

    if not failed_ids:
        await callback.message.edit_text(
            "✅ Неудавшихся каналов не осталось — повторять нечего.",
            parse_mode="HTML",
            reply_markup=_back_menu_kb().as_markup(),
        )
        return

    # 3) Новая операция только по упавшим каналам (channel_ids фильтр в _exec_mass_publish)
    retry_params: dict = {
        "text": params.get("text") or params.get("mp_text") or "",
        "delay_seconds": int(params.get("delay_seconds") or params.get("delay") or 30),
        "account_ids": params.get("account_ids") or [],
        "channel_ids": failed_ids,
    }
    if params.get("media_file_id") and params.get("media_type"):
        retry_params["media_file_id"] = params["media_file_id"]
        retry_params["media_type"] = params["media_type"]

    try:
        new_op_id = await operation_bus.submit(
            pool,
            callback.from_user.id,
            "mass_publish",
            retry_params,
            total_items=len(failed_ids),
            receipt_source_op_id=src_op_id,
        )
    except (operation_bus.DeadLetterReceiptPending,
            operation_bus.DeadLetterSourceBusy) as exc:
        # Текст отказа — КОНСТАНТА движка (по-русски), а не `str(исключения)`:
        # через текст исключения в сообщение бота однажды придёт английская
        # фраза с `<…>`, и Telegram отвергнет HTML целиком. Храповик
        # `test_no_raw_exception_text_in_bot_replies` держит это правило.
        log.warning("повтор не поставлен в очередь: %s", type(exc).__name__)
        message = (operation_bus.DEAD_LETTER_RECEIPT_PENDING_MESSAGE
                   if isinstance(exc, operation_bus.DeadLetterReceiptPending)
                   else operation_bus.DEAD_LETTER_SOURCE_BUSY_MESSAGE)
        await callback.message.edit_text(message, reply_markup=_back_menu_kb().as_markup())
        return
    except Exception as exc:
        log.exception("mass_publish retry submit error: %s", exc)
        await callback.message.edit_text(
            f"⚠️ Не удалось поставить повтор в очередь: {owner_error(exc)}",
            parse_mode="HTML",
            reply_markup=_back_menu_kb().as_markup(),
        )
        return

    await callback.message.edit_text(
        f"🔁 <b>Повтор поставлен в очередь</b>\n\n"
        f"Каналов для повтора: <b>{len(failed_ids)}</b>\n"
        f"ID операции: <code>#{new_op_id}</code> (повтор #{src_op_id})\n\n"
        f"Вы получите уведомление по мере выполнения.",
        parse_mode="HTML",
        reply_markup=_back_menu_kb().as_markup(),
    )


# NOTE: _mpub_bg was removed — it was dead code.
# Actual publishing is executed by op_worker._exec_mass_publish via the operation queue.
# The queue path: confirm_send → operation_bus.submit → op_worker picks up → _exec_mass_publish


# ══════════════════════════════════════════════════════════════════════════
# DRY RUN
# ══════════════════════════════════════════════════════════════════════════


@router.callback_query(MassPubCb.filter(F.action == "dry_run"))
async def cb_mpub_dry_run(
    callback: CallbackQuery, pool: asyncpg.Pool, state: FSMContext
) -> None:
    await safe_answer(callback)
    from bot.utils.subscription import require_plan

    if not await require_plan(pool, callback.from_user.id, _STARTER):
        await callback.message.edit_text(
            locked_text("Сухой прогон", _STARTER),
            parse_mode="HTML",
            reply_markup=_back_menu_kb().as_markup(),
        )
        return
    try:
        accounts = await _get_active_accounts(pool, callback.from_user.id)
    except Exception as e:
        log.warning('handler error in cb_mpub_dry_run: %s', e)
        await state.clear()
        await callback.message.edit_text(
            "❌ Ошибка загрузки аккаунтов. Попробуйте позже.",
            parse_mode="HTML",
            reply_markup=_back_menu_kb().as_markup(),
        )
        return
    if not accounts:
        await state.clear()
        await callback.message.edit_text(
            "⚠️ Нет активных аккаунтов.",
            parse_mode="HTML",
            reply_markup=no_accounts_kb(back=MassPubCb(action="menu")),
        )
        return
    await state.update_data(
        target_type="all",
        target_acc_ids=[a["id"] for a in accounts],
        dry_run=True,
        delay_s=30,
        timing_key="delay_30s",
    )
    await state.set_state(MassPublishFSM2.waiting_text)
    await _ask_post_text(callback, edit=True)


# ══════════════════════════════════════════════════════════════════════════
# HISTORY
# ══════════════════════════════════════════════════════════════════════════


@router.callback_query(MassPubCb.filter(F.action == "history"))
async def cb_mpub_history(callback: CallbackQuery, pool: asyncpg.Pool) -> None:
    await safe_answer(callback)
    # Служебные строки журнала (выдача админки, промоут-трюк, фолбэк ссылкой) —
    # не цели: иначе в истории у операции без единой упавшей цели стояло бы
    # «ошибок: 1». Правда про них одна — operation_bus.REAL_TARGET_SQL.
    from services.operation_bus import REAL_TARGET_SQL

    rows: list[asyncpg.Record] = []
    try:
        rows = await pool.fetch(
            "SELECT oq.id, oq.status, oq.total_items, oq.done_items, oq.created_at, "
            "       oq.finished_at, oq.error_msg, "
            "       (SELECT COUNT(*) FROM operation_log ol "
            "        WHERE ol.op_id = oq.id AND ol.status='error'"
            + REAL_TARGET_SQL + ") AS err_cnt "
            "FROM operation_queue oq "
            "WHERE oq.owner_id=$1 AND oq.op_type='mass_publish' "
            "ORDER BY oq.created_at DESC LIMIT 10",
            callback.from_user.id,
        )
    except Exception as e:
        log.warning('handler error in cb_mpub_history: %s', e)
        rows = []

    if not rows:
        await callback.message.edit_text(
            "📋 <b>История публикаций</b>\n\n"
            "Публикаций ещё не было.\n\n"
            "<i>Запустите публикацию — записи появятся здесь автоматически.</i>",
            parse_mode="HTML",
            reply_markup=_back_menu_kb().as_markup(),
        )
        return

    _status_icon = {
        "done": "✅",
        "partial": "⚠️",
        "running": "⏳",
        "pending": "🕐",
        "failed": "❌",
        "cancelled": "🚫",
        "skipped": "⏭",
    }
    lines = ["📋 <b>История публикаций (последние 10)</b>\n"]
    kb = InlineKeyboardBuilder()
    retry_btns = 0
    for r in rows:
        icon = _status_icon.get(r["status"], "❓")
        done = r["done_items"] or 0
        total = r["total_items"] or 0
        created = r["created_at"].strftime("%d.%m %H:%M") if r["created_at"] else "—"
        err_hint = (
            f" — {html.escape(r['error_msg'][:40])}" if r.get("error_msg") else ""
        )
        err_cnt = r["err_cnt"] or 0
        fail_hint = f" · ❌ {err_cnt}" if err_cnt else ""
        lines.append(f"{icon} {created} — {done}/{total} каналов{fail_hint}{err_hint}")
        # Повтор неудавшихся — для завершённых операций с реальными ошибками каналов
        if r["status"] in ("done", "failed") and err_cnt > 0:
            kb.button(
                text=f"🔁 Повторить #{r['id']} ({err_cnt})",
                callback_data=MassPubCb(action="retry_failed", target_id=r["id"]),
            )
            retry_btns += 1

    kb.button(
        text="📋 Открыть очередь", callback_data=MassOpCb(action="queue", op_type="all", page=0)
    )
    kb.button(text="◀️ Назад", callback_data=MassPubCb(action="menu"))
    kb.adjust(*([1] * retry_btns + [1, 1]))
    await callback.message.edit_text(
        "\n".join(lines),
        parse_mode="HTML",
        reply_markup=kb.as_markup(),
    )
