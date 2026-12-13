"""Super-admin panel — platform management, monitoring, token vault, user control."""

from __future__ import annotations
from services.security import safe_csv_writer  # выгрузка без формул
import asyncio
import functools
import hmac as _hmac
import html as _html
import io
import logging
import os
from datetime import datetime, timezone

import asyncpg
import aiohttp
from aiogram import Router, F
from aiogram.fsm.context import FSMContext
from aiogram.types import BufferedInputFile, CallbackQuery, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

from aiogram.filters import Command, StateFilter
from bot.utils.op_names import op_name
from bot.keyboards import main_menu
from bot.utils.picker_cap import cap_slice as _cap, cap_note_button as _cap_note
from bot.utils.subscription import get_free_mode, set_free_mode
from bot.utils.event_status import mark_handled_error
from bot.middlewares.subscription_gate import (
    get_gate_enabled,
    set_gate_enabled,
    set_gate_channels,
    get_gate_channels,
    check_membership as gate_check_membership,
    build_gate_text,
    build_gate_markup,
)
from bot.states import GateAddFSM, InfragramChannelFSM, AiKeyFSM
from config import ADMIN_SECRET
from database import db
from services import railway_api
from services.logger import log_exc_swallow
from bot.utils.op_helpers import safe_answer, terminal_kb, cancel_kb
from bot.utils.owner_error import owner_error

log = logging.getLogger(__name__)
from bot.utils.fmt import num_ru  # noqa: E402

router = Router()

_NOTIFY_NEW_USERS = True  # toggle via /admin toggle_notify; loaded from DB at startup


def set_notify_new_users(enabled: bool) -> None:
    """Обновить in-memory кэш тумблера уведомлений (вызывается при старте из БД)."""
    global _NOTIFY_NEW_USERS
    _NOTIFY_NEW_USERS = bool(enabled)

# Пользователи, вошедшие через ADMIN_SECRET.
#
# Это КЭШ строк platform_admin_sessions, а не источник правды (находка аудита
# №3). Источник — БД: от этого множества зависит решение о доступе, и пока оно
# жило только в памяти, вход в боте не давал доступа в мини-аппе (другой
# процесс), доступ не истекал вовсе и терялся при перезапуске.
#
# Читается синхронно (_is_admin вызывается из 62 мест — делать его async
# значило бы переписать пол-бота), поэтому запись идёт СКВОЗЬ: grant пишет в БД
# и сразу в кэш, а фоновое обновление подтягивает чужие входы.
_session_admins: set[int] = set()

# Срок сессии. Дефолт 30 дней: сегодня доступ живёт до перезапуска процесса
# (на практике недели), поэтому более короткий срок выкинул бы вошедших раньше,
# чем это происходит сейчас. Главное — что срок вообще ПОЯВИЛСЯ и настраивается.
_ADMIN_SESSION_TTL_H = 24 * 30
try:
    _ADMIN_SESSION_TTL_H = max(1, int(os.getenv("ADMIN_SESSION_TTL_HOURS", "") or _ADMIN_SESSION_TTL_H))
except (TypeError, ValueError):
    pass


async def grant_session_admin(pool, uid: int) -> None:
    """Выдать сессионный доступ: в БД (для всех процессов) и в локальный кэш."""
    _session_admins.add(int(uid))
    if pool is None:
        return
    try:
        await pool.execute(
            """INSERT INTO platform_admin_sessions(user_id, granted_at, expires_at)
               VALUES($1, now(), now() + make_interval(hours => $2))
               ON CONFLICT (user_id) DO UPDATE
               SET granted_at = now(), expires_at = EXCLUDED.expires_at""",
            int(uid), _ADMIN_SESSION_TTL_H,
        )
    except Exception as exc:
        # Fail-open по кэшу: в ЭТОМ процессе доступ уже выдан, но остальные его
        # не увидят — это заметно в логе, а не молча.
        log.warning("grant_session_admin: не записал сессию uid=%s: %s", uid, exc)


async def live_session_admins(pool) -> set[int]:
    """Живые сессии админки прямо из БД — для тех, кому надо ТОЧНО сейчас.

    Отличается от `refresh_session_admins` тем, что ничего не меняет в кэше и
    возвращает множество. Нужна оповещениям: они живут в процессе воркера, где
    кэш сессий может быть пустым (фоновое обновление — это процесс бота), а
    получателя алерта угадывать нельзя. Один SELECT на такт сторожа.

    Fail-open на кэш: недоступная база не должна сужать список получателей
    сильнее, чем он есть.
    """
    if pool is None:
        return set(_session_admins)
    try:
        rows = await pool.fetch(
            "SELECT user_id FROM platform_admin_sessions WHERE expires_at > now()")
    except Exception as exc:
        log.debug("live_session_admins: %s", exc)
        return set(_session_admins)
    return {int(r["user_id"]) for r in rows}


async def refresh_session_admins(pool) -> int:
    """Подтянуть живые сессии из БД в кэш процесса. Возвращает их число.

    Заменяет множество целиком: так истёкшие и отозванные уходят сами, без
    отдельной логики удаления.
    """
    if pool is None:
        return len(_session_admins)
    try:
        rows = await pool.fetch(
            "SELECT user_id FROM platform_admin_sessions WHERE expires_at > now()")
    except Exception as exc:
        log.debug("refresh_session_admins: %s", exc)
        return len(_session_admins)   # fail-open: держим прошлый кэш
    fresh = {int(r["user_id"]) for r in rows}
    _session_admins.clear()
    _session_admins.update(fresh)
    return len(fresh)


async def run_session_admin_refresh(pool) -> None:
    """Фоновое обновление кэша: вход в одном процессе виден остальным."""
    while True:
        await refresh_session_admins(pool)
        await asyncio.sleep(60)


def _is_admin(uid: int) -> bool:
    # Сессионный доступ (через секретную фразу)
    if uid in _session_admins:
        return True
    # Постоянный доступ (через ADMIN_IDS в env — читаем динамически)
    raw = os.getenv("ADMIN_IDS", "")
    ids = {int(x.strip()) for x in raw.split(",") if x.strip().isdigit()}
    return bool(ids) and uid in ids


def _is_permanent_admin(uid: int) -> bool:
    """Только ADMIN_IDS — без входа по секретной фразе.

    Выгрузка токенов ВСЕХ ботов платформы — это ключи от ботов всех клиентов
    сразу. Сессионный админ — тот, кто знает фразу; утечка фразы не должна
    одним нажатием отдавать всю платформу.
    """
    raw = os.getenv("ADMIN_IDS", "")
    ids = {int(x.strip()) for x in raw.split(",") if x.strip().isdigit()}
    return bool(ids) and uid in ids


def _is_env_action(action: str) -> bool:
    return action in ("env_list", "env_add") or action.startswith("env_edit:")


def is_admin(uid: int) -> bool:
    """Public alias for _is_admin — checks both env ADMIN_IDS and session admins."""
    return _is_admin(uid)


# ── Keyboards ─────────────────────────────────────────────────────────────────


def _legacy_admin_main_kb(new_error_reports: int = 0):
    kb = InlineKeyboardBuilder()
    kb.button(text="👥 Пользователи платформы", callback_data="adm:users")
    kb.button(text="💳 Подписки & платежи", callback_data="adm:subs")
    kb.button(text="🤖 Все боты & токены", callback_data="adm:bots")
    kb.button(text="📊 Системная статистика", callback_data="adm:stats")
    kb.button(text="📈 Операции платформы", callback_data="adm:platform_ops")
    kb.button(text="💰 Цены на подписки", callback_data="adm:prices")
    kb.button(text="⚙️ Методы оплаты", callback_data="adm:pay_cfg")
    kb.button(text="📨 Рассылка всем пользователям", callback_data="adm:broadcast")
    _notify_icon = "✅" if _NOTIFY_NEW_USERS else "❌"
    kb.button(
        text=f"🔔 Уведомления о новых {_notify_icon}", callback_data="adm:notify_toggle"
    )
    _free_icon = "✅ ВКЛ" if get_free_mode() else "❌ ВЫКЛ"
    kb.button(text=f"🆓 Бесплатный режим: {_free_icon}", callback_data="adm:free_mode_toggle")
    kb.button(text="🚫 Заблокировать пользователя", callback_data="adm:block_ask")
    kb.button(text="✅ Разблокировать пользователя", callback_data="adm:unblock_ask")
    kb.button(text="🗑 Удалить данные пользователя", callback_data="adm:delete_ask")
    kb.button(text="💰 Выдать подписку", callback_data="adm:grant_ask")
    kb.button(text="❌ Забрать подписку", callback_data="adm:revoke_ask")
    kb.button(text="💰 Массовая выдача подписок", callback_data="adm:bulk_grant_ask")
    kb.button(text="⚔️ Выдать доступ к жалобам", callback_data="adm:strike_grant_ask")
    kb.button(text="⚔️ Забрать доступ к жалобам", callback_data="adm:strike_revoke_ask")
    kb.button(text="📁 Экспорт токенов (файл)", callback_data="adm:tokens_file")
    kb.button(text="📋 Экспорт пользователей (CSV)", callback_data="adm:users_csv")
    kb.button(text="🔍 Поиск пользователя", callback_data="adm:find_user")
    kb.button(text="⚙️ Системный режим «Рой»", callback_data="adm:swarm_mode")
    kb.button(text="🧹 Очистка данных", callback_data="adm:cleanup_ask")
    kb.button(text="🤖 AI-ключи (провайдеры)", callback_data="adm:ai_keys")
    kb.button(text="📊 Лимит действий/сутки", callback_data="adm:budget")
    kb.button(text="🔑 Переменные Railway", callback_data="adm:env_list")
    _err_label = (
        f"🐛 Отчёты об ошибках ({new_error_reports} новых)"
        if new_error_reports > 0
        else "🐛 Отчёты об ошибках"
    )
    kb.button(text=_err_label, callback_data="adm:error_reports")
    kb.button(text="◀️ Выйти из админки", callback_data="adm:exit")
    kb.adjust(2)
    return kb.as_markup()


# ── Список отображаемых переменных (с метками) ────────────────────────────────

# Structured admin dashboard. The legacy keyboard above is intentionally kept as a
# fallback reference while the live panel uses compact role-based sections.


def _admin_main_kb(new_error_reports: int = 0):
    kb = InlineKeyboardBuilder()
    err_label = (
        f"🐛 Ошибки ({new_error_reports})" if new_error_reports > 0 else "🐛 Ошибки"
    )
    kb.button(text="📊 Обзор", callback_data="adm:main")
    kb.button(text="👥 Пользователи", callback_data="adm:section_users")
    kb.button(text="📨 Рассылка", callback_data="adm:broadcast")
    kb.button(text="💳 Деньги", callback_data="adm:section_billing")
    kb.button(text="🤖 Боты / токены", callback_data="adm:section_assets")
    kb.button(text="⚙️ Операции", callback_data="adm:section_ops")
    kb.button(text="🧠 AI / провайдеры", callback_data="adm:section_ai")
    kb.button(text="🛠 Система", callback_data="adm:section_system")
    kb.button(text="📢 Канал Infragram", callback_data="adm:bm_channel")
    kb.button(text=err_label, callback_data="adm:error_reports")
    kb.button(text="🚪 Выйти", callback_data="adm:exit")
    kb.adjust(2, 2, 2, 2, 2, 1)
    return kb.as_markup()


def _admin_section_kb(section: str, new_error_reports: int = 0):
    kb = InlineKeyboardBuilder()
    if section == "users":
        kb.button(text="👥 Последние пользователи", callback_data="adm:users")
        kb.button(text="🔍 Найти пользователя", callback_data="adm:find_user")
        kb.button(text="🚫 Заблокировать", callback_data="adm:block_ask")
        kb.button(text="✅ Разблокировать", callback_data="adm:unblock_ask")
        kb.button(text="🗑 Удалить данные", callback_data="adm:delete_ask")
        kb.button(text="📋 Экспорт CSV", callback_data="adm:users_csv")
        kb.button(text="📨 Рассылка пользователям", callback_data="adm:broadcast")
        kb.button(text="🔔 Уведомления", callback_data="adm:notify_toggle")
        kb.button(text="🏠 Админка", callback_data="adm:main")
        kb.adjust(2, 2, 2, 2, 1)
    elif section == "billing":
        kb.button(text="💳 Активные подписки", callback_data="adm:subs")
        kb.button(text="💰 Выдать подписку", callback_data="adm:grant_ask")
        kb.button(text="❌ Забрать подписку", callback_data="adm:revoke_ask")
        kb.button(text="💰 Массовая выдача", callback_data="adm:bulk_grant_ask")
        kb.button(text="💵 Цены", callback_data="adm:prices")
        kb.button(text="⚙️ Методы оплаты", callback_data="adm:pay_cfg")
        kb.button(text="🏠 Админка", callback_data="adm:main")
        kb.adjust(2, 2, 2, 1)
    elif section == "assets":
        kb.button(text="🤖 Все боты", callback_data="adm:bots")
        kb.button(text="📁 Экспорт токенов", callback_data="adm:tokens_file")
        kb.button(text="⚔️ Выдать доступ к жалобам", callback_data="adm:strike_grant_ask")
        kb.button(text="⚔️ Забрать доступ к жалобам", callback_data="adm:strike_revoke_ask")
        kb.button(text="🏠 Админка", callback_data="adm:main")
        kb.adjust(2, 2, 1)
    elif section == "ops":
        kb.button(text="📊 Логи действий", callback_data="adm:logs")
        kb.button(text="📈 Очередь операций", callback_data="adm:platform_ops")
        kb.button(text="🔐 Аудит TG-операций", callback_data="adm:audit_log")
        kb.button(text="📊 Системная статистика", callback_data="adm:stats")
        kb.button(text="🧹 Очистка данных", callback_data="adm:cleanup_ask")
        kb.button(text="🔀 Параллельные операции", callback_data="adm:fleet_par")
        kb.button(text="🏠 Админка", callback_data="adm:main")
        kb.adjust(1, 2, 2, 1, 1)
    elif section == "ai":
        kb.button(text="🧠 Статус AI", callback_data="adm:ai_status")
        kb.button(text="🔑 Переменные AI", callback_data="adm:env_list")
        kb.button(text="⚙️ Режим «Рой»", callback_data="adm:swarm_mode")
        kb.button(text="🏠 Админка", callback_data="adm:main")
        kb.adjust(1)
    elif section == "system":
        free_icon = "✅ ВКЛ" if get_free_mode() else "❌ ВЫКЛ"
        notify_icon = "✅" if _NOTIFY_NEW_USERS else "❌"
        kb.button(
            text=f"🆓 Бесплатный режим: {free_icon}", callback_data="adm:free_mode_toggle"
        )
        kb.button(
            text=f"🔔 Новые пользователи: {notify_icon}",
            callback_data="adm:notify_toggle",
        )
        kb.button(text="🔑 Переменные Railway", callback_data="adm:env_list")
        kb.button(text="⚙️ Режим «Рой»", callback_data="adm:swarm_mode")
        _gate_icon = "✅ ВКЛ" if get_gate_enabled() else "❌ ВЫКЛ"
        kb.button(text=f"🔒 Подписка-гейт: {_gate_icon}", callback_data="adm:gate")
        err_label = (
            f"🐛 Отчёты ({new_error_reports})"
            if new_error_reports > 0
            else "🐛 Отчёты об ошибках"
        )
        kb.button(text=err_label, callback_data="adm:error_reports")
        kb.button(text="🏠 Админка", callback_data="adm:main")
        kb.adjust(1)
    return kb.as_markup()


_ENV_VARS: list[tuple[str, str]] = [
    ("AI_PROVIDER_ORDER", "🧠 AI Provider Order"),
    ("OPENROUTER_MODELS", "🧠 OpenRouter Models"),
    ("GROQ_API_KEY", "🧠 Groq Key"),
    ("GROQ_MODEL", "🧠 Groq Model"),
    ("GEMINI_API_KEY", "🧠 Gemini Key"),
    ("GEMINI_MODEL", "🧠 Gemini Model"),
    ("MANAGER_BOT_TOKEN", "🤖 Bot Token"),
    ("ADMIN_IDS", "👑 Admin IDs"),
    ("ADMIN_SECRET", "🔐 Admin Secret"),
    ("TON_WALLET", "💎 TON Wallet"),
    ("TON_API_KEY", "🔑 TON API Key"),
    ("TRON_WALLET", "💵 TRON Wallet"),
    ("TRON_API_KEY", "🔑 TRON API Key"),
    ("OPENROUTER_API_KEY", "🤖 OpenRouter Key"),
    ("OPENROUTER_MODEL", "🧠 OpenRouter Model"),
    ("ANTHROPIC_API_KEY", "🧠 Anthropic Key"),
    ("TG_API_ID", "📱 TG API ID"),
    ("TG_API_HASH", "📱 TG API Hash"),
    ("BROADCAST_DELAY", "⏱ Broadcast Delay"),
    ("RAILWAY_TOKEN", "🚂 Railway Token"),
    ("RAILWAY_PROJECT_ID", "🚂 Railway Project ID"),
]
_ENV_KEYS = {k for k, _ in _ENV_VARS}


def _env_list_kb(vars_online: dict[str, str] | None = None):
    kb = InlineKeyboardBuilder()
    for key, label in _ENV_VARS:
        if vars_online is not None:
            val = vars_online.get(key, "")
            status = "✅" if val else "❌"
        else:
            # No Railway API data — fall back to local os.environ
            status = "✅" if os.getenv(key) else "❌"
        kb.button(text=f"{status} {label}", callback_data=f"adm:env_edit:{key}")
    kb.button(text="➕ Добавить переменную", callback_data="adm:env_add")
    kb.button(text="🔄 Обновить список", callback_data="adm:env_list")
    kb.button(text="◀️ Главное меню админки", callback_data="adm:main")
    kb.adjust(1)
    return kb.as_markup()


def _back_kb():
    kb = InlineKeyboardBuilder()
    kb.button(text="◀️ Главное меню админки", callback_data="adm:main")
    return kb.as_markup()


# ── /admin команда ─────────────────────────────────────────────────────────────


@router.message(Command("admin"))
async def cmd_admin(message: Message, pool: asyncpg.Pool) -> None:
    uid = message.from_user.id
    if _is_admin(uid):
        await _show_admin_main(message, pool, edit=False)
        return
    # Если ADMIN_IDS пустой но ADMIN_SECRET задан — подсказываем как войти
    if ADMIN_SECRET:
        await message.answer(
            "🔑 <b>Введите секретную фразу для доступа к AdminPanel</b>\n\n"
            f"Ваш ID: <code>{uid}</code>",
            parse_mode="HTML", reply_markup=cancel_kb(),
        )
    # Иначе — молчим (не раскрываем существование команды)


@router.message(Command("admin_onboarding"))
async def cmd_admin_onboarding(message: Message, pool: asyncpg.Pool) -> None:
    """Воронка онбординга: доля дошедших по шагам и время до первого результата.
    /admin_onboarding [дней], по умолчанию 30."""
    if not _is_admin(message.from_user.id):
        return
    from services import onboarding as _onb
    arg = (message.text or "").split(maxsplit=1)
    try:
        days = max(1, min(365, int(arg[1]))) if len(arg) > 1 else 30
    except ValueError:
        days = 30
    try:
        d = await _onb.activation_report(pool, days)
    except Exception:
        log.exception("admin_onboarding")
        await message.answer("⚠️ Отчёт не собрался — подробности в логе.")
        return
    await message.answer(_onb.format_activation_report(d), parse_mode="HTML")


@router.message(Command("admin_log"))
async def cmd_admin_log(message: Message, pool: asyncpg.Pool) -> None:
    """Последние 30 записей журнала админ-действий (admin_audit_log)."""
    if not _is_admin(message.from_user.id):
        return
    try:
        rows = await pool.fetch(
            "SELECT admin_id, action, target_user_id, source, created_at "
            "FROM admin_audit_log ORDER BY created_at DESC LIMIT 30")
    except Exception:
        log_exc_swallow(log, "admin_log: журнал не прочитан",
                        user_id=message.from_user.id)
        await message.answer("❌ Журнал сейчас недоступен.", reply_markup=terminal_kb())
        return
    if not rows:
        await message.answer("Журнал админ-действий пуст.", reply_markup=terminal_kb())
        return
    lines = ["🧾 <b>Журнал админ-действий</b> (последние 30)", ""]
    for r in rows:
        ts = r["created_at"].strftime("%d.%m %H:%M") if r["created_at"] else "—"
        tgt = f" → <code>{r['target_user_id']}</code>" if r["target_user_id"] else ""
        lines.append(
            f"{ts} · <code>{r['admin_id']}</code> · {_html.escape(r['source'] or '')} · "
            f"{_html.escape((r['action'] or '')[:80])}{tgt}")
    await message.answer("\n".join(lines), parse_mode="HTML", reply_markup=terminal_kb())


async def _fleet_parallel_apply(pool: asyncpg.Pool, uid: int, raw: "str | None") -> str:
    """Применить режим (raw: off | all | owners:…; None — только показать) и
    вернуть текст экрана. Одна дверь для команды и кнопок админ-панели."""
    from services import shared_sessions as _ss
    note = ""
    if raw is not None:
        try:
            mode, owners = await _ss.save_mode(pool, raw)
            try:
                await db.log_admin_action(
                    pool, uid, f"fleet_parallel {_ss.format_mode(mode, owners)}",
                    source="bot")
            except Exception:
                log_exc_swallow(log, "fleet_parallel: журнал не записан", user_id=uid)
            note = "\n\n✔️ Сохранено. Исполнитель подхватит изменение за полминуты."
        except Exception:
            log_exc_swallow(log, "fleet_parallel: режим не записан", user_id=uid)
            note = "\n\n❌ Не удалось сохранить — база недоступна. Режим не изменился."
    else:
        await _ss.refresh_from_db(pool, force_read=True)
    mode, owners = _ss.current_mode()
    st = _ss.stats()
    if mode == "all":
        head = "✅ <b>Включено для всех.</b> На одном аккаунте одновременно идут до трёх операций."
    elif mode == "owners":
        head = ("🧪 <b>Включено только для:</b> "
                + ", ".join(f"<code>{o}</code>" for o in sorted(owners))
                + ". У остальных операции на аккаунте идут по очереди.")
    else:
        head = "⏸ <b>Выключено.</b> Операции на одном аккаунте идут по очереди, как раньше."
    return (
        "🔀 <b>Параллельные операции на одном аккаунте</b>\n\n"
        f"{head}\n\n"
        "Как работает: у аккаунта одно общее подключение к Telegram, и через него "
        "одновременно идут несколько операций (например, инвайт и рассылка), как у "
        "живого человека. Пока аккаунт делят, между его действиями держится пауза, "
        "чтобы не ловить ограничения.\n\n"
        f"Сейчас в этом процессе: подключений {st['connections']}, "
        f"делят аккаунт {st['shared']}."
        f"{note}"
    )


@router.message(Command("fleet_parallel"))
async def cmd_fleet_parallel(message: Message, pool: asyncpg.Pool) -> None:
    """То же, что кнопка «🔀 Параллельные операции» в разделе «Операции» админки.

    /fleet_parallel            — показать режим
    /fleet_parallel me         — включить только для себя
    /fleet_parallel 111 222    — включить для этих владельцев
    /fleet_parallel all        — включить для всех (по умолчанию)
    /fleet_parallel off        — выключить
    """
    uid = message.from_user.id
    if not _is_admin(uid):
        return  # молчим — не раскрываем команду
    parts = (message.text or "").split()[1:]
    raw = None
    if parts:
        arg = parts[0].lower()
        if arg == "me":
            raw = f"owners:{uid}"
        elif arg in ("all", "off"):
            raw = arg
        elif all(p.isdigit() for p in parts):
            raw = "owners:" + ",".join(parts)
        else:
            await message.answer(
                "Не понял. Проще всего — кнопкой: /admin → «⚙️ Операции» → "
                "«🔀 Параллельные операции».",
                reply_markup=terminal_kb())
            return
    text = await _fleet_parallel_apply(pool, uid, raw)
    await message.answer(text, parse_mode="HTML", reply_markup=terminal_kb())


@router.message(Command("backup"))
async def cmd_backup(message: Message, pool: asyncpg.Pool, bot) -> None:
    """Снять бэкап БД по требованию и отправить его в чат назначения (админ)."""
    if not _is_admin(message.from_user.id):
        return  # молчим — не раскрываем команду
    from services import db_backup
    dest = db_backup.backup_chat_id()
    if dest is None:
        await message.answer(
            "⚠️ Некуда слать бэкап: задайте <code>DB_BACKUP_CHAT_ID</code> "
            "(id приватного канала/чата, где бот — админ) или <code>ADMIN_IDS</code>.",
            parse_mode="HTML", reply_markup=terminal_kb())
        return
    await message.answer("🗄 Снимаю бэкап БД…")
    res = await db_backup.run_backup_once(pool, bot, note="ручной запуск")
    parts = res.get("parts")
    telegram_confirmed = res.get("ok") is True and type(parts) is int and parts > 0
    s3_confirmed = res.get("ok") is True and bool(res.get("s3"))
    if not (telegram_confirmed or s3_confirmed):
        text = "❌ Ни одна копия не подтверждена. Проверьте журнал резервного копирования."
    else:
        text = f"🗄 Бэкап: {res['size'] / (1024*1024):.1f} МБ.\n"
        text += (f"Telegram: приняты все части ({parts})." if telegram_confirmed
                 else "Telegram: доставка не подтверждена.")
        if s3_confirmed:
            text += "\nS3: копия подтверждена."
        elif res.get("s3_error"):
            text += "\nS3: копия не подтверждена."
    await message.answer(text, reply_markup=terminal_kb())


@router.message(Command("reconcile_payments"))
async def cmd_reconcile_payments(message: Message, pool: asyncpg.Pool, bot) -> None:
    """Восстановить подписки из истории платежей (CryptoBot + Telegram Stars).

    Без аргумента — сухой прогон (только показать). `/reconcile_payments apply` —
    реально записать восстановленные подписки в БД.
    """
    # The report includes identifiable billing history. Admin authority
    # alone does not make the chat a private destination for that history.
    user = getattr(message, "from_user", None)
    chat = getattr(message, "chat", None)
    uid = getattr(user, "id", None)
    if (
        not isinstance(uid, int) or uid <= 0
        or getattr(user, "is_bot", False)
        or getattr(chat, "type", None) != "private"
        or getattr(chat, "id", None) != uid
        or getattr(message, "business_connection_id", None) is not None
        or getattr(message, "date", None) == 0
        or not _is_admin(uid)
    ):
        return
    apply = (message.text or "").strip().lower().endswith("apply")
    from services import payment_recovery
    await message.answer(
        "🔎 Собираю историю платежей…" if not apply
        else "♻️ Восстанавливаю подписки из истории платежей…")
    try:
        async with aiohttp.ClientSession() as http:
            rep = await payment_recovery.reconcile(pool, bot, http, dry_run=not apply)
    except Exception as e:
        await message.answer(f"❌ Ошибка: {owner_error(e)}", reply_markup=terminal_kb())
        return
    lines = [
        f"{'♻️ Применено' if apply else '🔎 Сухой прогон'}",
        f"Получено строк истории: <b>{rep['found']}</b> ({rep.get('by_source', {})})",
        f"Платящих с действующей подпиской: <b>{rep['active']}</b>",
    ]
    if rep.get("receipt_duplicates"):
        lines.append(f"Повторных записей не учтено: <b>{rep['receipt_duplicates']}</b>")
    if rep.get("receipt_review"):
        lines.append(f"На ручную проверку из-за квитанций: <b>{rep['receipt_review']}</b>")
    if apply:
        lines.append(f"Восстановлено отсутствующих подписок: <b>{rep['applied']}</b>")
        if rep["failed"]:
            lines.append(f"Не удалось восстановить: <b>{rep['failed']}</b>")
    else:
        lines.append(f"Можно восстановить отсутствующих записей: <b>{rep['eligible']}</b>")
        lines.append("Для записи: <code>/reconcile_payments apply</code>")
    lines.append(f"Существующих записей не изменено: <b>{rep['preserved']}</b>")
    if rep.get("sample"):
        lines.append("Расчёт по истории провайдеров, не текущий тариф:")
    for s in rep.get("sample", [])[:10]:
        lines.append(f"• <code>{s['user_id']}</code> {s['plan']} до "
                     f"{s['expires_at'][:10]} ({s['payments']} плат.)")
    await message.answer("\n".join(lines), parse_mode="HTML",
                         reply_markup=terminal_kb())


@router.message(Command("trial_stats"))
async def cmd_trial_stats(message: Message, pool: asyncpg.Pool) -> None:
    """Конверсия «пробный период → оплата» и квота бесплатного тарифа (админ)."""
    if not _is_admin(message.from_user.id):
        return
    from services import free_quota, trial
    try:
        c = await trial.conversion(pool, 90)
        q = await pool.fetchrow(
            "SELECT count(*) AS owners, count(*) FILTER (WHERE used >= $1) AS spent "
            "FROM free_op_usage WHERE month = $2",
            free_quota.monthly_limit(), free_quota.month_start())
    except Exception as e:
        await message.answer(f"❌ Не удалось посчитать: {owner_error(e)}", reply_markup=terminal_kb())
        return
    rate = f"{c['rate']} %" if c["rate"] is not None else "— (ни один триал ещё не закончился)"
    med = f"{c['median_days']} дн." if c["median_days"] is not None else "—"
    await message.answer(
        "📈 <b>Пробный период → оплата</b> (90 дней)\n\n"
        f"Выдано триалов: <b>{c['granted']}</b>, ещё идут: <b>{c['running']}</b>\n"
        f"Оплатили после триала: <b>{c['converted']}</b>\n"
        f"Конверсия закончившихся: <b>{rate}</b>\n"
        f"Медиана до оплаты: <b>{med}</b>\n\n"
        "🆓 <b>Бесплатный тариф в этом месяце</b>\n"
        f"Тратили квоту операций: <b>{int(q['owners'] or 0)}</b>, "
        f"исчерпали: <b>{int(q['spent'] or 0)}</b>",
        parse_mode="HTML", reply_markup=terminal_kb())


# ── Секретная фраза для входа в админку ────────────────────────────────────────


# Короче этой длины фраза не принимается вовсе. Фраза даёт ПОЛНЫЙ доступ к
# платформе (все аккаунты, сессии, платежи всех владельцев), а угадывать её
# можно сообщениями боту без ограничения попыток — короткую переберут. Порог
# мягкий (энтропию длина не меряет), но отсекает «admin», «1234» и им подобные.
ADMIN_SECRET_MIN_LEN = 12


@functools.lru_cache(maxsize=1)
def _complain_short_secret() -> None:
    """Сказать в лог, почему вход по фразе выключен. Не чаще раза за процесс."""
    log.error(
        "admin: ADMIN_SECRET короче %d символов — вход в админку по секретной "
        "фразе ОТКЛЮЧЁН. Задайте длинную случайную фразу или впишите свой ID "
        "в ADMIN_IDS.", ADMIN_SECRET_MIN_LEN)


def admin_secret_matches(text: str | None, secret: str | None = None) -> bool:
    """Совпало ли сообщение с секретной фразой входа в админку.

    Три условия, и каждое закрывает свою дыру:
      * фраза задана и не короче ADMIN_SECRET_MIN_LEN — иначе её перебирают;
      * сравнение через compare_digest по байтам — без утечки по времени и без
        TypeError на не-ASCII;
      * пробелы по краям не прощаются: фраза — это секрет, а не команда.
    """
    secret = ADMIN_SECRET if secret is None else secret
    if not secret or not text:
        return False
    if len(secret) < ADMIN_SECRET_MIN_LEN:
        _complain_short_secret()
        return False
    return _hmac.compare_digest(text.encode("utf-8"), secret.encode("utf-8"))


async def _notify_admins_of_grant(bot, message: Message) -> None:
    """Сообщить постоянным админам, что кто-то вошёл по секретной фразе.

    Выдача платформенного доступа — событие, о котором владелец должен узнать
    сразу, а не найти в логе: если фраза утекла, это единственный сигнал.
    Сам вошедший уведомление не получает (он и так видит ответ).
    """
    try:
        from config import ADMIN_IDS
    except Exception:
        return
    u = message.from_user
    who = f"@{u.username}" if getattr(u, "username", None) else (u.full_name or "без имени")
    text = (
        "🔐 <b>Вход в админку по секретной фразе</b>\n\n"
        f"Кто: {_html.escape(who)} (ID <code>{u.id}</code>)\n"
        f"Срок доступа: {_ADMIN_SESSION_TTL_H} ч\n\n"
        "Если это не вы и не ваш сотрудник — смените ADMIN_SECRET и "
        "перезапустите сервис: сессия истечёт, новая по старой фразе не выдастся."
    )
    for aid in ADMIN_IDS:
        if int(aid) == int(u.id):
            continue
        try:
            await bot.send_message(int(aid), text, parse_mode="HTML")
        except Exception:
            log_exc_swallow(log, "Не удалось уведомить админа о входе по фразе",
                            user_id=int(aid))


@router.message(
    F.chat.type == "private",
    F.text.func(lambda t: admin_secret_matches(t)),
)
async def cmd_admin_secret(message: Message, pool: asyncpg.Pool = None, bot=None) -> None:
    # Секретная фраза совпала — даём сессионный доступ без проверки ADMIN_IDS.
    # Пишем СКВОЗЬ в БД: иначе доступ виден только этому процессу (в мини-аппе
    # или на другой реплике человек остался бы не-админом) и не истекал бы.
    #
    # Только личный чат: в группе фраза видна всем участникам, и удалить её бот
    # может лишь с правами администратора чата.
    await grant_session_admin(pool, message.from_user.id)
    log.warning("AUDIT admin_session_granted user_id=%s username=%s ttl_h=%s",
                message.from_user.id, getattr(message.from_user, "username", None),
                _ADMIN_SESSION_TTL_H)
    if pool is not None:
        await db.log_admin_action(
            pool, message.from_user.id, "admin_session_granted", None,
            {"ttl_h": _ADMIN_SESSION_TTL_H,
             "username": getattr(message.from_user, "username", None)},
            source="secret")
    if bot is not None:
        await _notify_admins_of_grant(bot, message)
    try:
        await message.delete()
    except Exception:
        log_exc_swallow(
            log,
            "Не удалось удалить сообщение с секретной фразой",
            user_id=message.from_user.id,
        )
    kb = InlineKeyboardBuilder()
    kb.button(text="🔑 Открыть Админ Меню", callback_data="adm:main")
    await message.answer(
        f"🔑 Доступ предоставлен\n\n"
        f"💡 Ваш ID: <code>{message.from_user.id}</code>\n"
        f"Добавьте его в переменную <code>ADMIN_IDS</code> через Railway чтобы зафиксировать доступ.",
        parse_mode="HTML",
        reply_markup=kb.as_markup(),
    )


async def _show_admin_main(msg_or_cb, pool: asyncpg.Pool, edit: bool = True) -> None:
    # All stats in a single round-trip instead of 8 sequential queries
    try:
        row = await pool.fetchrow(
            """SELECT
                (SELECT COUNT(*)           FROM managed_bots)                                      AS total_bots,
                (SELECT COUNT(*)           FROM subscriptions WHERE is_active=true AND expires_at > now()) AS total_subs,
                (SELECT COUNT(*)           FROM payments WHERE status='confirmed')                 AS total_payments,
                (SELECT COALESCE(SUM(amount_usd),0) FROM payments WHERE status='confirmed')       AS revenue,
                (SELECT COUNT(*)           FROM platform_users)                                    AS total_users,
                (SELECT COUNT(*)           FROM platform_users
                    WHERE COALESCE(registered_at, first_seen) >= CURRENT_DATE)                     AS today_users,
                (SELECT COUNT(*)           FROM error_reports WHERE status='new')                  AS new_error_reports,
                (SELECT COUNT(*)           FROM operation_queue WHERE status='running')            AS active_ops,
                (SELECT COUNT(*)           FROM operation_queue WHERE status='pending')            AS pending_ops"""
        )
    except Exception:
        row = None
        log_exc_swallow(log, "_show_admin_main stats query failed")

    total_bots = int(row["total_bots"] or 0) if row else 0
    total_subs = int(row["total_subs"] or 0) if row else 0
    total_payments = int(row["total_payments"] or 0) if row else 0
    revenue = float(row["revenue"] or 0) if row else 0.0
    total_users = int(row["total_users"] or 0) if row else 0
    today_users = int(row["today_users"] or 0) if row else 0
    new_error_reports = int(row["new_error_reports"] or 0) if row else 0
    active_ops = int(row["active_ops"] or 0) if row else 0
    pending_ops = int(row["pending_ops"] or 0) if row else 0

    queue_str = ""
    if active_ops or pending_ops:
        queue_str = f"\n⚡ Операций в работе: <b>{active_ops}</b> · в очереди: <b>{pending_ops}</b>"

    text = (
        "🛡 <b>Admin Panel</b>\n\n"
        f"👥 Всего пользователей: <b>{total_users}</b> (+{today_users} сегодня)\n"
        f"🤖 Ботов в системе: <b>{total_bots}</b>\n"
        f"💳 Активных подписок: <b>{total_subs}</b>\n"
        f"✅ Оплат подтверждено: <b>{total_payments}</b>\n"
        f"💰 Выручка (USD): <b>${float(revenue):.2f}</b>"
        f"{queue_str}\n\n"
        f"📅 {datetime.now(timezone.utc).strftime('%d.%m.%Y %H:%M:%S')} UTC"
    )
    kb = _admin_main_kb(new_error_reports=int(new_error_reports))
    if edit and hasattr(msg_or_cb, "message"):
        try:
            await msg_or_cb.message.edit_text(text, parse_mode="HTML", reply_markup=kb)
        except Exception as e:
            log.warning('handler error in _show_admin_main: %s', e)
            if "message is not modified" not in str(e):
                raise
    else:
        target = msg_or_cb if hasattr(msg_or_cb, "answer") else msg_or_cb.message
        await target.answer(text, parse_mode="HTML", reply_markup=kb)


# ── Callback dispatcher ────────────────────────────────────────────────────────


@router.callback_query(F.data.startswith("adm:") & ~F.data.startswith("adm:gate"))
async def cb_admin(
    callback: CallbackQuery, pool: asyncpg.Pool, http: aiohttp.ClientSession,
    state: FSMContext,
) -> None:
    if not _is_admin(callback.from_user.id):
        await callback.answer("⛔ Только для администраторов платформы.", show_alert=True)
        return
    await safe_answer(callback)
    action = callback.data.removeprefix("adm:")

    # Переменные окружения — это ADMIN_IDS, ADMIN_SECRET, токен бота и строка
    # базы. Вошедший по секретной фразе дописывал себя в ADMIN_IDS и забирал
    # платформу целиком. Только постоянные админы (ADMIN_IDS).
    if _is_env_action(action) and not _is_permanent_admin(callback.from_user.id):
        await callback.message.answer(
            "⛔️ Переменные окружения доступны только постоянным "
            "администраторам (ADMIN_IDS), не по секретной фразе.",
            reply_markup=_back_kb(),
        )
        return

    if action == "main":
        # Возврат в главное меню админки отменяет любой незавершённый флоу
        # («введите ID», «отправьте текст рассылки» и т.п.) — иначе залипшее
        # admin_state ловит СЛЕДУЮЩЕЕ сообщение админа (любое, не обязательно
        # предназначенное этому флоу) как его ввод. Раньше очистки тут не было.
        try:
            await pool.execute(
                "DELETE FROM admin_state WHERE admin_id=$1", callback.from_user.id)
        except Exception:
            log_exc_swallow(log, "admin_state delete failed on return to main menu")
        await _show_admin_main(callback, pool, edit=True)

    elif action == "section_users":
        await _adm_section_users(callback, pool)

    elif action in ("fleet_par", "fleet_par_all", "fleet_par_me", "fleet_par_off"):
        raw = {"fleet_par_all": "all", "fleet_par_off": "off",
               "fleet_par_me": f"owners:{callback.from_user.id}"}.get(action)
        text = await _fleet_parallel_apply(pool, callback.from_user.id, raw)
        kb = InlineKeyboardBuilder()
        kb.button(text="✅ Включить для всех", callback_data="adm:fleet_par_all")
        kb.button(text="🧪 Только для меня", callback_data="adm:fleet_par_me")
        kb.button(text="⏸ Выключить", callback_data="adm:fleet_par_off")
        kb.button(text="🔄 Обновить", callback_data="adm:fleet_par")
        kb.button(text="⬅️ Операции", callback_data="adm:section_ops")
        kb.adjust(1, 2, 2)
        try:
            await callback.message.edit_text(text, parse_mode="HTML",
                                             reply_markup=kb.as_markup())
        except Exception as e:
            if "message is not modified" not in str(e):
                await callback.message.answer(text, parse_mode="HTML",
                                              reply_markup=kb.as_markup())

    elif action == "section_billing":
        await _adm_section_billing(callback, pool)

    elif action == "section_assets":
        await _adm_section_assets(callback, pool)

    elif action == "section_ops":
        await _adm_section_ops(callback, pool)

    elif action == "section_ai":
        await _adm_section_ai(callback, pool)

    elif action == "section_system":
        await _adm_section_system(callback, pool)

    elif action == "users":
        await _adm_users(callback, pool)

    elif action == "subs":
        await _adm_subscriptions(callback, pool)

    elif action == "bots":
        await _adm_bots_summary(callback, pool)

    elif action == "stats":
        await _adm_system_stats(callback, pool)

    elif action == "broadcast":
        kb = InlineKeyboardBuilder()
        kb.button(text="👥 Все пользователи платформы", callback_data="adm:bc_seg:all")
        kb.button(text="🆓 Только бесплатный", callback_data="adm:bc_seg:free")
        kb.button(text="💎 Только платные", callback_data="adm:bc_seg:paid")
        kb.button(text="🤖 Аудиториям всех ботов", callback_data="adm:bc_botusers")
        kb.button(text="📢 Во все каналы/группы", callback_data="adm:bc_channels")
        kb.button(text="◀️ Главное меню админки", callback_data="adm:main")
        kb.adjust(1)
        await callback.message.edit_text(
            "📨 <b>Рассылка владельца сервиса</b>\n\n"
            "Выберите <b>сегмент</b> получателей:\n\n"
            "👥 <b>Все</b> — все зарегистрированные пользователи\n"
            "🆓 <b>Бесплатный</b> — пользователи без подписки\n"
            "💎 <b>Платные</b> — пользователи с активной подпиской\n\n"
            "🤖 <b>Аудиториям ботов</b> — подписчики всех управляемых ботов\n"
            "📢 <b>Каналы/группы</b> — пост во все подключённые каналы",
            parse_mode="HTML",
            reply_markup=kb.as_markup(),
        )

    elif action.startswith("bc_seg:"):
        seg = action.removeprefix("bc_seg:")
        seg_labels = {
            "all":  "всем пользователям платформы",
            "free": "пользователям без подписки",
            "paid": "платным пользователям",
        }
        seg_label = seg_labels.get(seg, seg)
        await callback.message.edit_text(
            f"📨 <b>Рассылка</b> → {seg_label}\n\n"
            "Отправьте текст сообщения следующим сообщением.",
            parse_mode="HTML",
            reply_markup=_back_kb(),
        )
        try:
            await pool.execute(
                "INSERT INTO admin_state(admin_id, state, data) "
                "VALUES($1,'broadcast',$2) "
                "ON CONFLICT(admin_id) DO UPDATE SET state='broadcast',data=$2",
                callback.from_user.id,
                seg,
            )
        except Exception:
            log_exc_swallow(log, "admin_state insert failed for bc_seg")

    elif action in ("bc_platform", "bc_botusers", "bc_channels"):
        _bc_states = {
            "bc_platform": (
                "broadcast",
                "📨 <b>Рассылка пользователям платформы</b>\n\n"
                "Отправьте текст сообщения следующим сообщением.\n"
                "Его получат все зарегистрированные пользователи платформы.",
            ),
            "bc_botusers": (
                "broadcast_bots",
                "🤖 <b>Рассылка аудиториям ботов</b>\n\n"
                "Отправьте текст сообщения следующим сообщением.\n"
                "Каждый управляемый бот отправит его своим подписчикам.",
            ),
            "bc_channels": (
                "broadcast_channels",
                "📢 <b>Рассылка в каналы/группы</b>\n\n"
                "Отправьте текст поста следующим сообщением.\n"
                "Он будет опубликован во всех подключённых каналах и группах "
                "через привязанные аккаунты.",
            ),
        }
        _bc_state, _bc_text = _bc_states[action]
        await callback.message.edit_text(
            _bc_text, parse_mode="HTML", reply_markup=_back_kb()
        )
        try:
            await pool.execute(
                "INSERT INTO admin_state(admin_id, state, data) "
                "VALUES($1,$2,'') "
                "ON CONFLICT(admin_id) DO UPDATE SET state=$2,data=''",
                callback.from_user.id,
                _bc_state,
            )
        except Exception:
            log_exc_swallow(log, "admin_state insert failed for broadcast")

    elif action == "notify_toggle":
        global _NOTIFY_NEW_USERS
        _NOTIFY_NEW_USERS = not _NOTIFY_NEW_USERS
        # Персист в platform_settings — иначе тумблер сбрасывался при каждом рестарте
        try:
            await db.set_platform_setting(
                pool, "notify_new_users", "true" if _NOTIFY_NEW_USERS else "false"
            )
        except Exception:
            log_exc_swallow(log, "notify_toggle: persist failed")
        await _show_admin_main(callback, pool, edit=True)

    elif action == "free_mode_toggle":
        new_state = not get_free_mode()
        set_free_mode(new_state)
        actual_state = get_free_mode()
        await db.set_platform_setting(
            pool, "free_mode", "true" if actual_state else "false"
        )
        if new_state and not actual_state:
            await callback.message.answer(
                "⚠️ Бесплатный режим заблокирован.\n"
                "Установите переменную <code>ALLOW_GLOBAL_FREE_MODE=true</code> на сервере.",
                parse_mode="HTML",
                reply_markup=terminal_kb(),
            )
        await _show_admin_main(callback, pool, edit=True)

    elif action == "block_ask":
        await callback.message.edit_text(
            "🚫 <b>Заблокировать пользователя</b>\n\nОтправьте Telegram ID (число):",
            parse_mode="HTML",
            reply_markup=_back_kb(),
        )
        try:
            await pool.execute(
                "INSERT INTO admin_state(admin_id,state,data) VALUES($1,'block','') "
                "ON CONFLICT(admin_id) DO UPDATE SET state='block',data=''",
                callback.from_user.id,
            )
        except Exception:
            log_exc_swallow(log, "admin_state insert failed for block")

    elif action == "unblock_ask":
        await callback.message.edit_text(
            "✅ <b>Разблокировать пользователя</b>\n\nОтправьте Telegram ID:",
            parse_mode="HTML",
            reply_markup=_back_kb(),
        )
        try:
            await pool.execute(
                "INSERT INTO admin_state(admin_id,state,data) VALUES($1,'unblock','') "
                "ON CONFLICT(admin_id) DO UPDATE SET state='unblock',data=''",
                callback.from_user.id,
            )
        except Exception:
            log_exc_swallow(log, "admin_state insert failed for unblock")

    elif action == "delete_ask":
        await callback.message.edit_text(
            "🗑 <b>Удалить все данные пользователя</b>\n\n"
            "⚠️ Это действие необратимо! Отправьте Telegram ID:",
            parse_mode="HTML",
            reply_markup=_back_kb(),
        )
        try:
            await pool.execute(
                "INSERT INTO admin_state(admin_id,state,data) VALUES($1,'delete_user','') "
                "ON CONFLICT(admin_id) DO UPDATE SET state='delete_user',data=''",
                callback.from_user.id,
            )
        except Exception:
            log_exc_swallow(log, "admin_state insert failed for delete_user")

    elif action == "grant_ask":
        await callback.message.edit_text(
            "💰 <b>Выдать подписку</b>\n\n"
            "Отправьте в формате:\n"
            "<code>USER_ID план месяцев</code>\n\n"
            "Пример: <code>123456789 paid 3</code>\n"
            "Планы: <code>paid</code> (старые названия тоже принимаются: starter, pro, enterprise)",
            parse_mode="HTML",
            reply_markup=_back_kb(),
        )
        try:
            await pool.execute(
                "INSERT INTO admin_state(admin_id,state,data) VALUES($1,'grant','') "
                "ON CONFLICT(admin_id) DO UPDATE SET state='grant',data=''",
                callback.from_user.id,
            )
        except Exception:
            log_exc_swallow(log, "admin_state insert failed for grant")

    elif action == "revoke_ask":
        await callback.message.edit_text(
            "❌ <b>Забрать подписку</b>\n\n"
            "Отправьте Telegram ID пользователя:\n"
            "<code>USER_ID</code>\n\n"
            "Пример: <code>123456789</code>\n\n"
            "Подписка будет деактивирована, пользователь вернётся на бесплатный план.",
            parse_mode="HTML",
            reply_markup=_back_kb(),
        )
        try:
            await pool.execute(
                "INSERT INTO admin_state(admin_id,state,data) VALUES($1,'revoke','') "
                "ON CONFLICT(admin_id) DO UPDATE SET state='revoke',data=''",
                callback.from_user.id,
            )
        except Exception:
            log_exc_swallow(log, "admin_state insert failed for revoke")

    elif action == "tokens_file":
        await _adm_send_tokens_file(callback, pool)

    elif action == "users_csv":
        await _adm_send_users_csv(callback, pool)

    elif action == "find_user":
        await callback.message.edit_text(
            "🔍 <b>Поиск пользователя</b>\n\nОтправьте Telegram ID:",
            parse_mode="HTML",
            reply_markup=_back_kb(),
        )
        try:
            await pool.execute(
                "INSERT INTO admin_state(admin_id,state,data) VALUES($1,'find','') "
                "ON CONFLICT(admin_id) DO UPDATE SET state='find',data=''",
                callback.from_user.id,
            )
        except Exception:
            log_exc_swallow(log, "admin_state insert failed for find")

    elif action == "prices":
        await _adm_prices(callback)

    elif action.startswith("price_edit:"):
        plan = action.split(":", 1)[1]
        await _adm_price_edit_ask(callback, pool, plan)

    elif action == "pay_cfg":
        from bot.handlers.subscription import (
            _payment_settings_text,
            _payment_settings_kb,
        )

        await callback.message.edit_text(
            _payment_settings_text(),
            parse_mode="HTML",
            reply_markup=_payment_settings_kb(),
        )

    elif action == "swarm_mode":
        await _adm_swarm_mode(callback, pool)

    elif action == "ai_status":
        await _adm_ai_status(callback, pool)

    elif action == "env_list":
        await _adm_env_list(callback, http)

    elif action.startswith("env_edit:"):
        key = action.split(":", 1)[1]
        await _adm_env_edit_ask(callback, pool, key)

    elif action == "env_add":
        await callback.message.edit_text(
            "➕ <b>Добавить переменную</b>\n\n"
            "Отправьте в формате:\n<code>КЛЮЧ значение</code>\n\n"
            "Пример: <code>MY_VAR hello123</code>",
            parse_mode="HTML",
            reply_markup=_back_kb(),
        )
        try:
            await pool.execute(
                "INSERT INTO admin_state(admin_id,state,data) VALUES($1,'env_add','') "
                "ON CONFLICT(admin_id) DO UPDATE SET state='env_add',data=''",
                callback.from_user.id,
            )
        except Exception:
            log_exc_swallow(log, "admin_state insert failed for env_add")

    elif action.startswith("env_del:"):
        key = action.split(":", 1)[1]
        await _adm_env_delete(callback, http, key)

    elif action.startswith("set_mode:"):
        mode = action.split(":", 1)[1]
        await db.set_system_mode(pool, mode)
        await _adm_swarm_mode(callback, pool)

    elif action == "strike_grant_ask":
        await callback.message.edit_text(
            "⚔️ <b>Выдать доступ к жалобам</b>\n\n"
            "Отправьте Telegram ID пользователя:\n"
            "<code>USER_ID</code>\n\n"
            "Пример: <code>123456789</code>\n\n"
            "Доступ будет активирован немедленно.",
            parse_mode="HTML",
            reply_markup=_back_kb(),
        )
        try:
            await pool.execute(
                "INSERT INTO admin_state(admin_id,state,data) VALUES($1,'strike_grant','') "
                "ON CONFLICT(admin_id) DO UPDATE SET state='strike_grant',data=''",
                callback.from_user.id,
            )
        except Exception:
            log_exc_swallow(log, "admin_state insert failed for strike_grant")

    elif action == "strike_revoke_ask":
        await callback.message.edit_text(
            "⚔️ <b>Забрать доступ к жалобам</b>\n\n"
            "Отправьте Telegram ID пользователя:\n"
            "<code>USER_ID</code>\n\n"
            "Пример: <code>123456789</code>\n\n"
            "доступ к жалобам будет немедленно отозван.",
            parse_mode="HTML",
            reply_markup=_back_kb(),
        )
        try:
            await pool.execute(
                "INSERT INTO admin_state(admin_id,state,data) VALUES($1,'strike_revoke','') "
                "ON CONFLICT(admin_id) DO UPDATE SET state='strike_revoke',data=''",
                callback.from_user.id,
            )
        except Exception:
            log_exc_swallow(log, "admin_state insert failed for strike_revoke")

    elif action == "bulk_grant_ask":
        await callback.message.edit_text(
            "💰 <b>Массовая выдача подписок</b>\n\n"
            "Отправьте список пользователей и план:\n\n"
            "<code>USER_ID план месяцев</code> — по одному на строку\n\n"
            "Пример:\n"
            "<code>123456 paid 3\n789012 paid 1\n345678 paid 6</code>\n\n"
            "Планы: <code>paid</code> (старые названия тоже принимаются: starter, pro, enterprise)",
            parse_mode="HTML",
            reply_markup=_back_kb(),
        )
        try:
            await pool.execute(
                "INSERT INTO admin_state(admin_id,state,data) VALUES($1,'bulk_grant','') "
                "ON CONFLICT(admin_id) DO UPDATE SET state='bulk_grant',data=''",
                callback.from_user.id,
            )
        except Exception:
            log_exc_swallow(log, "admin_state insert failed for bulk_grant")

    elif action == "logs":
        await _adm_logs(callback, pool, source="ui", status_filter=None, page=0)

    elif action == "logs_err":
        await _adm_logs(callback, pool, source="ui", status_filter="error", page=0)

    elif action == "logs_ops":
        await _adm_logs(callback, pool, source="ops", status_filter=None, page=0)

    elif action == "logs_ops_err":
        await _adm_logs(callback, pool, source="ops", status_filter="error", page=0)

    elif action.startswith("logs_p:"):
        # logs_p:ui:none:0  or  logs_p:ops:error:1
        parts = action.split(":")
        if len(parts) == 4:
            src = parts[1]
            sf = parts[2] if parts[2] != "none" else None
            pg = int(parts[3])
            await _adm_logs(callback, pool, source=src, status_filter=sf, page=pg)

    elif action.startswith("logs_csv:"):
        # logs_csv:ui:none  or  logs_csv:ops:error
        parts = action.split(":")
        src = parts[1] if len(parts) > 1 else "ui"
        sf = parts[2] if len(parts) > 2 and parts[2] != "none" else None
        await _adm_logs_csv(callback, pool, source=src, status_filter=sf)

    elif action.startswith("logs_uid:"):
        uid_str = action.split(":", 1)[1]
        try:
            target_uid = int(uid_str)
        except ValueError:
            await callback.answer("⚠️ Кнопка устарела. Откройте раздел заново.", show_alert=True)
            return
        await _adm_logs(
            callback,
            pool,
            source="ui",
            status_filter=None,
            page=0,
            owner_filter=target_uid,
        )

    elif action == "logs_find_user":
        await callback.message.edit_text(
            "🔍 <b>Логи по пользователю</b>\n\nВведите Telegram ID пользователя:",
            parse_mode="HTML",
            reply_markup=_back_kb(),
        )
        try:
            await pool.execute(
                "INSERT INTO admin_state(admin_id,state,data) VALUES($1,'logs_find_user','') "
                "ON CONFLICT(admin_id) DO UPDATE SET state='logs_find_user',data=''",
                callback.from_user.id,
            )
        except Exception:
            log_exc_swallow(log, "admin_state insert failed for logs_find_user")

    elif action == "platform_ops":
        await _adm_platform_ops(callback, pool)

    elif action == "cleanup_ask":
        await callback.message.edit_text(
            "🧹 <b>Очистка устаревших данных</b>\n\n"
            "Это удалит старые записи, освободив место в БД:\n"
            "• Лог флудов старше 30 дней\n"
            "• Завершённые операции старше 7 дней\n"
            "• Аудит операций старше 30 дней\n\n"
            "⚠️ <b>Действие необратимо!</b>\n\n"
            "Введите <code>CLEAN</code> для подтверждения:",
            parse_mode="HTML",
            reply_markup=_back_kb(),
        )
        try:
            await pool.execute(
                "INSERT INTO admin_state(admin_id,state,data) VALUES($1,'cleanup','') "
                "ON CONFLICT(admin_id) DO UPDATE SET state='cleanup',data=''",
                callback.from_user.id,
            )
        except Exception:
            log_exc_swallow(log, "admin_state insert failed for cleanup")

    elif action == "error_reports":
        await _adm_error_reports(callback, pool, page=0, status="new")

    elif action.startswith("failures"):
        _fd = action.split(":")[-1]
        await _adm_failures(callback, pool, days=int(_fd) if _fd.isdigit() else 7)

    elif action.startswith("error_reports:"):
        # Формат: error_reports:page:status  или  error_report:ID
        parts = action.split(":")
        if len(parts) == 3:
            page = int(parts[1])
            status = parts[2]
            await _adm_error_reports(callback, pool, page=page, status=status)
        else:
            await callback.message.edit_text(
                "⚠️ Кнопка устарела. Откройте раздел заново.", reply_markup=_back_kb()
            )

    elif action.startswith("error_report:"):
        parts = action.split(":")
        report_id = int(parts[1])
        await _adm_show_error_report(callback, pool, report_id)

    elif action.startswith("err_status:"):
        # Формат: err_status:ID:new_status
        parts = action.split(":")
        if len(parts) >= 3:
            report_id = int(parts[1])
            new_status = parts[2]
            await _adm_set_error_report_status(callback, pool, report_id, new_status)
        else:
            await callback.message.edit_text(
                "⚠️ Кнопка устарела. Откройте раздел заново.", reply_markup=_back_kb()
            )

    elif action == "audit_log":
        try:
            rows = await pool.fetch(
                """SELECT occurred_at, owner_id, action, target, result, error_msg
                   FROM operation_audit
                   ORDER BY occurred_at DESC LIMIT 25"""
            )
        except Exception as e:
            log.warning('handler error in cb_admin: %s', e)
            rows = []
        if rows:
            lines = []
            for r in rows:
                dt = (
                    r["occurred_at"].strftime("%d.%m %H:%M")
                    if r.get("occurred_at")
                    else "?"
                )
                uid = r.get("owner_id") or "?"
                act = r.get("action") or "?"
                res = r.get("result") or "?"
                tgt = r.get("target") or ""
                tgt_str = f" → {tgt[:20]}" if tgt else ""
                res_emoji = (
                    "✅" if res == "success" else ("⚠️" if res == "flood_wait" else "❌")
                )
                lines.append(f"<code>{dt}</code> uid:{uid} {act}{tgt_str} {res_emoji}")
            text = "🔐 <b>Аудит операций (последние 25)</b>\n\n" + "\n".join(lines)
        else:
            text = "🔐 <b>Аудит операций</b>\n\nЗаписей нет."
        kb = InlineKeyboardBuilder()
        kb.button(text="◀️ Назад", callback_data="adm:section_ops")
        kb.button(text="🏠 Главное меню", callback_data="adm:main")
        kb.adjust(1)
        await callback.message.edit_text(
            text, parse_mode="HTML", reply_markup=kb.as_markup()
        )

    elif action == "exit":
        await callback.message.edit_text(
            "👋 Вышли из админки.",
            reply_markup=main_menu(is_admin=True),
        )

    elif action == "bm_channel":
        await _adm_bm_channel(callback, pool)

    elif action == "bm_channel_set_id":
        await state.set_state(InfragramChannelFSM.set_channel_id)
        await callback.message.edit_text(
            "📢 <b>Настройка канала Infragram</b>\n\n"
            "Введите ID или @username канала:\n"
            "<i>Примеры: @InfragramChannel или -1001234567890</i>\n\n"
            "Бот должен быть администратором канала с правом публикации.",
            parse_mode="HTML", reply_markup=cancel_kb(),
        )

    elif action == "bm_post_update":
        await state.set_state(InfragramChannelFSM.write_post)
        await state.update_data(post_type="custom")
        kb2 = InlineKeyboardBuilder()
        kb2.button(text="❌ Отмена", callback_data="adm:bm_channel")
        kb2.adjust(1)
        await callback.message.edit_text(
            "📝 <b>Новый пост в канал Infragram</b>\n\n"
            "Напишите текст поста (HTML поддерживается):\n\n"
            "<i>Совет: используйте <b>жирный</b>, <i>курсив</i>, <code>код</code>, "
            "ссылки через &lt;a href=&quot;...&quot;&gt;текст&lt;/a&gt;</i>",
            parse_mode="HTML",
            reply_markup=kb2.as_markup(),
        )

    elif action == "bm_post_feature":
        from services import botmother_channel as _bmc
        ok = await _bmc.post_promo(pool, callback.bot)
        status = "✅ Промо-пост опубликован!" if ok else "❌ Ошибка (канал не настроен?)"
        await callback.answer(status, show_alert=True)
        await _adm_bm_channel(callback, pool)

    elif action == "bm_post_adoffer":
        from services import botmother_channel as _bmc
        ok = await _bmc.post_promo_offer(pool, callback.bot)
        status = "✅ Рекламный оффер опубликован!" if ok else "❌ Ошибка (канал не настроен?)"
        await callback.answer(status, show_alert=True)
        await _adm_bm_channel(callback, pool)

    elif action == "bm_post_confirm":
        data = await state.get_data()
        await state.clear()
        text = data.get("post_text", "")
        if not text:
            await callback.answer("❌ Текст поста не найден.", show_alert=True)
            return
        from services import botmother_channel as _bmc
        ok = await _bmc.post(pool, callback.bot, text)
        status = "✅ Пост опубликован!" if ok else "❌ Ошибка публикации (канал не настроен?)"
        await callback.answer(status, show_alert=True)
        await _adm_bm_channel(callback, pool)

    elif action == "bc_cancel":
        try:
            await pool.execute(
                "DELETE FROM admin_state WHERE admin_id=$1", callback.from_user.id)
        except Exception:
            log_exc_swallow(log, "admin_state delete failed on bc_cancel")
        await callback.message.edit_text("❌ Рассылка отменена.", reply_markup=_admin_main_kb())

    elif action.startswith("bc_go:"):
        kind = action.removeprefix("bc_go:")
        row = await pool.fetchrow(
            "SELECT state, data FROM admin_state WHERE admin_id=$1", callback.from_user.id)
        if not row or row["state"] != f"{kind}:confirm":
            await callback.answer("⌛ Запрос устарел — начните заново.", show_alert=True)
            return
        try:
            await pool.execute(
                "DELETE FROM admin_state WHERE admin_id=$1", callback.from_user.id)
        except Exception:
            log_exc_swallow(log, "admin_state delete failed on bc_go")
        import json as _json
        payload = _json.loads(row["data"] or "{}")
        bc_text = str(payload.get("text") or "")
        bc_seg = str(payload.get("seg") or "")
        if not bc_text:
            await callback.message.edit_text("❌ Пустой текст — рассылка отменена.", reply_markup=terminal_kb())
            return
        try:
            await callback.message.edit_reply_markup(reply_markup=None)
        except Exception:
            pass
        if kind == "broadcast":
            await _do_broadcast_platform(callback.message, pool, bc_text, bc_seg)
        elif kind == "broadcast_bots":
            await _do_broadcast_bots(callback.message, pool, http, bc_text)
        elif kind == "broadcast_channels":
            await _do_broadcast_channels(callback.message, pool, bc_text)


# ── Sub-screens ───────────────────────────────────────────────────────────────


async def _fetchval_or_zero(pool: asyncpg.Pool, query: str) -> int:
    try:
        return int(await pool.fetchval(query) or 0)
    except Exception:
        log_exc_swallow(log, "Admin dashboard metric query failed")
        return 0


async def _new_error_report_count(pool: asyncpg.Pool) -> int:
    return await _fetchval_or_zero(
        pool, "SELECT COUNT(*) FROM error_reports WHERE status='new'"
    )


def _provider_status_line(name: str, key_name: str, model_name: str) -> str:
    key_ok = bool(os.getenv(key_name))
    model = os.getenv(model_name, "auto")
    status = "✅" if key_ok else "❌"
    return f"{status} <b>{name}</b> · модель: <code>{'авто' if model == 'auto' else _html.escape(model)}</code>"


async def _adm_section_users(callback: CallbackQuery, pool: asyncpg.Pool) -> None:
    try:
        row = await pool.fetchrow(
            """SELECT
                (SELECT COUNT(*) FROM platform_users)                                              AS total,
                (SELECT COUNT(*) FROM platform_users
                    WHERE COALESCE(registered_at, first_seen) >= CURRENT_DATE)                     AS today,
                (SELECT COUNT(*) FROM platform_users WHERE COALESCE(is_banned,false)=true)        AS banned,
                (SELECT COUNT(*) FROM subscriptions WHERE is_active=true AND expires_at > now())   AS subscribers"""
        )
    except Exception:
        row = None
        log_exc_swallow(log, "_adm_section_users stats query failed")
    total = int(row["total"] or 0) if row else 0
    today = int(row["today"] or 0) if row else 0
    banned = int(row["banned"] or 0) if row else 0
    subscribers = int(row["subscribers"] or 0) if row else 0
    text = (
        "👥 <b>Пользователи</b>\n\n"
        f"Всего: <b>{total}</b>\n"
        f"Новых сегодня: <b>{today}</b>\n"
        f"Активных подписок: <b>{subscribers}</b>\n"
        f"Заблокировано: <b>{banned}</b>\n\n"
        "Действия сгруппированы: просмотр, поиск, доступ, экспорт."
    )
    await callback.message.edit_text(
        text, parse_mode="HTML", reply_markup=_admin_section_kb("users")
    )


async def _adm_section_billing(callback: CallbackQuery, pool: asyncpg.Pool) -> None:
    try:
        row = await pool.fetchrow(
            """SELECT
                (SELECT COUNT(*) FROM subscriptions WHERE is_active=true AND expires_at > now())  AS active,
                (SELECT COUNT(*) FROM payments WHERE status='confirmed')                           AS confirmed,
                (SELECT COUNT(*) FROM payments WHERE status='pending')                             AS pending,
                (SELECT COALESCE(SUM(amount_usd),0) FROM payments WHERE status='confirmed')       AS revenue"""
        )
    except Exception:
        row = None
        log_exc_swallow(log, "_adm_section_billing stats query failed")
    active = int(row["active"] or 0) if row else 0
    confirmed = int(row["confirmed"] or 0) if row else 0
    pending = int(row["pending"] or 0) if row else 0
    revenue = float(row["revenue"] or 0.0) if row else 0.0
    text = (
        "💳 <b>Деньги и подписки</b>\n\n"
        f"Активные подписки: <b>{active}</b>\n"
        f"Подтверждённых оплат: <b>{confirmed}</b>\n"
        f"Ожидают оплаты: <b>{pending}</b>\n"
        f"Выручка: <b>${revenue:.2f}</b>\n\n"
        "Здесь выдача, отзыв, bulk-выдача, цены и платёжные методы."
    )
    await callback.message.edit_text(
        text, parse_mode="HTML", reply_markup=_admin_section_kb("billing")
    )


async def _adm_section_assets(callback: CallbackQuery, pool: asyncpg.Pool) -> None:
    async def _safe_count(query: str) -> int:
        try:
            return int(await pool.fetchval(query) or 0)
        except Exception as e:
            log.warning('handler error in _adm_section_assets: %s', e)
            return 0

    bots = await _safe_count("SELECT COUNT(*) FROM managed_bots")
    channels = await _safe_count("SELECT COUNT(*) FROM managed_channels")
    accounts = await _safe_count("SELECT COUNT(*) FROM tg_accounts WHERE COALESCE(is_active,true)=true")
    # strike_access — отдельная таблица с купившими доступ, а не колонка
    # platform_users: прежний запрос падал, и в сводке всегда стоял ноль.
    strike_users = await _safe_count("SELECT COUNT(*) FROM strike_access")
    text = (
        "🤖 <b>Боты, токены и Массовые жалобы</b>\n\n"
        f"Ботов в системе: <b>{bots}</b>\n"
        f"Каналов/чатов: <b>{channels}</b>\n"
        f"Активных TG-аккаунтов: <b>{accounts}</b>\n"
        f"доступов к жалобам: <b>{strike_users}</b>\n\n"
        "Здесь токены, рассылка и выдача доступа к массовым жалобам."
    )
    await callback.message.edit_text(
        text, parse_mode="HTML", reply_markup=_admin_section_kb("assets")
    )


async def _adm_section_ops(callback: CallbackQuery, pool: asyncpg.Pool) -> None:
    try:
        row = await pool.fetchrow(
            """SELECT
                (SELECT COUNT(*) FROM operation_queue WHERE status='running')                                           AS running,
                (SELECT COUNT(*) FROM operation_queue WHERE status='pending')                                           AS pending,
                (SELECT COUNT(*) FROM operation_queue
                    WHERE status='failed' AND finished_at > now() - INTERVAL '24 hours')                               AS failed,
                (SELECT COUNT(*) FROM account_flood_log WHERE created_at > now() - INTERVAL '24 hours')               AS floods"""
        )
    except Exception:
        row = None
        log_exc_swallow(log, "_adm_section_ops stats query failed")
    running = int(row["running"] or 0) if row else 0
    pending = int(row["pending"] or 0) if row else 0
    failed = int(row["failed"] or 0) if row else 0
    floods = int(row["floods"] or 0) if row else 0
    text = (
        "⚙️ <b>Операции и здоровье процессов</b>\n\n"
        f"В работе: <b>{running}</b>\n"
        f"В очереди: <b>{pending}</b>\n"
        f"Ошибок за 24ч: <b>{failed}</b>\n"
        f"Flood-событий за 24ч: <b>{floods}</b>\n\n"
        "Смотри очередь, аудит, статистику и чистку данных."
    )
    await callback.message.edit_text(
        text, parse_mode="HTML", reply_markup=_admin_section_kb("ops")
    )


async def _adm_section_ai(callback: CallbackQuery, pool: asyncpg.Pool) -> None:
    mode = await db.get_system_mode(pool)
    order = os.getenv("AI_PROVIDER_ORDER", "openrouter,gemini,groq")
    lines = [
        "🧠 <b>AI / провайдеры</b>",
        "",
        _provider_status_line("OpenRouter", "OPENROUTER_API_KEY", "OPENROUTER_MODEL"),
        _provider_status_line("Gemini", "GEMINI_API_KEY", "GEMINI_MODEL"),
        _provider_status_line("Groq", "GROQ_API_KEY", "GROQ_MODEL"),
        f"🔁 Порядок: <code>{_html.escape(order)}</code>",
        f"⚙️ Рой: <b>{_html.escape(mode.upper())}</b>",
        "",
        "Отсюда правим ключи, модели и режим работы системы.",
    ]
    await callback.message.edit_text(
        "\n".join(lines),
        parse_mode="HTML",
        reply_markup=_admin_section_kb("ai"),
    )


async def _adm_ai_status(callback: CallbackQuery, pool: asyncpg.Pool) -> None:
    """Живая проверка каждого провайдера ИИ, Claude первым. Общая дверь —
    ai_providers.ping_providers: своя копия пинга здесь считала «работает»
    любой ответ ниже 500 (отвергнутый ключ тоже) и не проверяла Claude."""
    from services.ai_providers import ping_providers

    await callback.message.edit_text(
        "🧠 <b>Проверяю AI провайдеры...</b>\n\n⏳ Тестирую соединение с каждым...",
        parse_mode="HTML",
    )

    results = await ping_providers()
    if not results:
        await callback.message.edit_text(
            "🧠 <b>Статус AI</b>\n\n❌ Нет настроенных провайдеров.\n\n"
            "Добавьте API ключи через 🔑 Переменные AI.",
            parse_mode="HTML",
            reply_markup=_admin_section_kb("ai"),
        )
        return

    lines = ["🧠 <b>Статус AI провайдеров (live)</b>", ""]
    for r in results:
        models = ", ".join(m for m in (r.get("models") or [r.get("model")]) if m)
        tail = f" · {_html.escape(models)}" if models else ""
        if r.get("ok"):
            lines.append(f"✅ <b>{_html.escape(r['name'])}</b> · {r['ms']} мс{tail}")
        else:
            why = _html.escape(r.get("reason") or "сбой")
            lines.append(f"❌ <b>{_html.escape(r['name'])}</b> · {why}{tail}")

    lines.extend(["", "<i>Обновлено сейчас</i>"])
    kb = InlineKeyboardBuilder()
    kb.button(text="🔄 Обновить", callback_data="adm:ai_status")
    kb.button(text="◀️ Назад", callback_data="adm:section_ai")
    kb.adjust(1)
    await callback.message.edit_text(
        "\n".join(lines),
        parse_mode="HTML",
        reply_markup=kb.as_markup(),
    )


async def _adm_section_system(callback: CallbackQuery, pool: asyncpg.Pool) -> None:
    mode, new_errors = await asyncio.gather(
        db.get_system_mode(pool),
        _new_error_report_count(pool),
        return_exceptions=True,
    )
    if isinstance(mode, BaseException):
        mode = "auto"
    if isinstance(new_errors, BaseException):
        new_errors = 0
    env_flags = {
        "Railway": bool(os.getenv("RAILWAY_TOKEN")),
        "TG API": bool(os.getenv("TG_API_ID") and os.getenv("TG_API_HASH")),
        "Manager token": bool(os.getenv("MANAGER_BOT_TOKEN")),
        "Admins": bool(os.getenv("ADMIN_IDS")),
    }
    env_lines = "\n".join(
        f"{'✅' if ok else '❌'} {name}" for name, ok in env_flags.items()
    )
    text = (
        "🛠 <b>Система</b>\n\n"
        f"Бесплатный режим: <b>{'ВКЛ' if get_free_mode() else 'ВЫКЛ'}</b>\n"
        f"Уведомления о новых: <b>{'ВКЛ' if _NOTIFY_NEW_USERS else 'ВЫКЛ'}</b>\n"
        f"режим «Роя»: <b>{_html.escape(mode.upper())}</b>\n"
        f"Новых отчётов об ошибках: <b>{new_errors}</b>\n\n"
        f"{env_lines}"
    )
    await callback.message.edit_text(
        text,
        parse_mode="HTML",
        reply_markup=_admin_section_kb("system", new_error_reports=new_errors),
    )


async def _adm_users(callback: CallbackQuery, pool: asyncpg.Pool) -> None:
    from bot.handlers.admin_users import AdminUserCb

    _PLAN_EMO = {"free": "🆓", "paid": "💎", "starter": "💎", "pro": "💎", "enterprise": "💎"}
    try:
        rows, total_row = await asyncio.gather(
            pool.fetch(
                """SELECT pu.user_id, pu.username, pu.first_name,
                          COALESCE(pu.current_plan, 'free') as current_plan,
                          COALESCE(pu.is_banned, false) as is_banned,
                          s.plan as sub_plan, s.expires_at as sub_exp
                   FROM platform_users pu
                   LEFT JOIN subscriptions s
                     ON s.user_id=pu.user_id AND s.is_active=true AND s.expires_at > now()
                   ORDER BY COALESCE(pu.registered_at, pu.first_seen) DESC NULLS LAST
                   LIMIT 15"""
            ),
            pool.fetchval("SELECT COUNT(*) FROM platform_users"),
        )
    except Exception as e:
        mark_handled_error(f"adm_users: {e}")
        await callback.message.edit_text(
            f"❌ <code>{owner_error(e)}</code>", parse_mode="HTML", reply_markup=_back_kb()
        )
        return
    total = total_row or 0
    kb = InlineKeyboardBuilder()
    lines = []
    for r in rows:
        plan = r["sub_plan"] or r["current_plan"] or "free"
        emo = _PLAN_EMO.get(plan, "❓")
        ban = "🚫 " if r["is_banned"] else ""
        raw_name = (
            f"@{r['username']}"
            if r["username"]
            else r["first_name"] or f"#{r['user_id']}"
        )
        name = _html.escape(raw_name)
        exp = ""
        if r["sub_exp"]:
            exp = f" до {r['sub_exp'].strftime('%d.%m')}"
        lines.append(f"{ban}{emo} {name} — {plan.upper()}{exp}")
        kb.button(
            text=f"{ban}{emo} {name[:22]}",
            callback_data=AdminUserCb(action="user_actions", user_id=r["user_id"]),
        )
    body = "\n".join(lines) if lines else "Нет зарегистрированных пользователей."
    kb.button(text="📋 Полный список", callback_data=AdminUserCb(action="list"))
    kb.button(text="📥 Экспорт CSV", callback_data=AdminUserCb(action="export_csv"))
    kb.button(text="◀️ Назад", callback_data="adm:main")
    kb.adjust(1)
    await callback.message.edit_text(
        f"👥 <b>Пользователи платформы</b> (всего: <b>{total}</b>)\n\n{body}",
        parse_mode="HTML",
        reply_markup=kb.as_markup(),
    )


async def _adm_subscriptions(callback: CallbackQuery, pool: asyncpg.Pool) -> None:
    try:
        active = await pool.fetch(
            "SELECT user_id, plan, expires_at FROM subscriptions "
            "WHERE is_active=true AND expires_at > now() ORDER BY expires_at DESC LIMIT 20"
        )
    except Exception:
        active = []
        log_exc_swallow(log, "_adm_subscriptions fetch active failed")
    try:
        expired = (
            await pool.fetchval(
                "SELECT COUNT(*) FROM subscriptions WHERE is_active=false OR expires_at <= now()"
            )
            or 0
        )
    except Exception:
        expired = 0
        log_exc_swallow(log, "_adm_subscriptions fetchval expired failed")
    lines = []
    for s in active:
        lines.append(
            f"<code>{s['user_id']}</code> — <b>{s['plan'].upper()}</b> "
            f"до {s['expires_at'].strftime('%d.%m.%Y')}"
        )
    body = "\n".join(lines) if lines else "Активных подписок нет."
    await callback.message.edit_text(
        f"💳 <b>Активные подписки</b>\n\n{body}\n\n<i>Истёкших: {expired}</i>",
        parse_mode="HTML",
        reply_markup=_back_kb(),
    )


async def _adm_bots_summary(callback: CallbackQuery, pool: asyncpg.Pool) -> None:
    try:
        bots = await pool.fetch(
            "SELECT bot_id, username, first_name, added_by, added_at "
            "FROM managed_bots ORDER BY added_at DESC LIMIT 20"
        )
    except Exception:
        bots = []
        log_exc_swallow(log, "_adm_bots_summary fetch failed")
    lines = []
    for b in bots:
        label = _html.escape(f"@{b['username']}" if b["username"] else (b["first_name"] or "unnamed"))
        lines.append(
            f"<code>{b['bot_id']}</code> {label} (owner: <code>{b['added_by']}</code>)"
        )
    body = "\n".join(lines) if lines else "Ботов нет."
    await callback.message.edit_text(
        f"🤖 <b>Последние 20 ботов в системе</b>\n\n{body}\n\n"
        "Для полного списка с токенами нажмите «Экспорт токенов».",
        parse_mode="HTML",
        reply_markup=_back_kb(),
    )


async def _adm_system_stats(callback: CallbackQuery, pool: asyncpg.Pool) -> None:
    try:
        total_msgs = (
            await pool.fetchval("SELECT COALESCE(SUM(sent_count),0) FROM broadcasts") or 0
        )
    except Exception as e:
        log.warning('handler error in _adm_system_stats: %s', e)
        total_msgs = 0
    try:
        total_bc = await pool.fetchval("SELECT COUNT(*) FROM broadcasts") or 0
    except Exception as e:
        log.warning('handler error in _adm_system_stats: %s', e)
        total_bc = 0
    try:
        total_relay = await pool.fetchval("SELECT COUNT(*) FROM relay_sessions") or 0
    except Exception as e:
        log.warning('handler error in _adm_system_stats: %s', e)
        total_relay = 0
    try:
        total_funnels = await pool.fetchval("SELECT COUNT(*) FROM funnels") or 0
    except Exception as e:
        log.warning('handler error in _adm_system_stats: %s', e)
        total_funnels = 0
    try:
        total_schedules = (
            await pool.fetchval(
                "SELECT COUNT(*) FROM scheduled_broadcasts WHERE status='pending'"
            )
            or 0
        )
    except Exception as e:
        log.warning('handler error in _adm_system_stats: %s', e)
        total_schedules = 0
    try:
        db_users = await pool.fetchval("SELECT COUNT(*) FROM bot_users") or 0
    except Exception as e:
        log.warning('handler error in _adm_system_stats: %s', e)
        db_users = 0
    mode = await db.get_system_mode(pool)

    await callback.message.edit_text(
        "📊 <b>Системная статистика</b>\n\n"
        f"💬 Сообщений отправлено: <b>{num_ru(int(total_msgs))}</b>\n"
        f"📢 Рассылок всего: <b>{num_ru(int(total_bc))}</b>\n"
        f"📨 Relay-диалогов: <b>{num_ru(int(total_relay))}</b>\n"
        f"🔗 Цепочек: <b>{num_ru(int(total_funnels))}</b>\n"
        f"⏰ Запланировано: <b>{num_ru(int(total_schedules))}</b>\n"
        f"👥 Записей в bot_users: <b>{num_ru(int(db_users))}</b>\n\n"
        f"🌐 Режим «Роя»: <b>{mode.upper()}</b>",
        parse_mode="HTML",
        reply_markup=_back_kb(),
    )


async def _adm_send_tokens_file(callback: CallbackQuery, pool: asyncpg.Pool) -> None:
    if not _is_permanent_admin(callback.from_user.id):
        await callback.message.answer(
            "⛔️ Выгрузка токенов доступна только постоянным администраторам "
            "(ADMIN_IDS), не по секретной фразе.",
            reply_markup=terminal_kb(),
        )
        return
    try:
        await db.log_admin_action(pool, callback.from_user.id,
                                  "export_all_bot_tokens", None, {})
    except Exception:
        log_exc_swallow(log, "_adm_send_tokens_file: журнал не записан")
    log.warning("AUDIT export_all_bot_tokens admin_id=%s", callback.from_user.id)
    try:
        from database.db import fetch_bots as _fetch_bots_adm
        bots = await _fetch_bots_adm(
            pool,
            "SELECT bot_id, username, first_name, token, added_by, added_at "
            "FROM managed_bots ORDER BY added_by, added_at"
        )
    except Exception as e:
        log_exc_swallow(log, "_adm_send_tokens_file fetch failed")
        await callback.message.answer(
            f"❌ Ошибка получения токенов: <code>{owner_error(e)}</code>",
            parse_mode="HTML",
            reply_markup=terminal_kb(),
        )
        return
    lines = ["BOT_ID\tUSERNAME\tNAME\tOWNER_ID\tCREATED\tTOKEN"]
    for b in bots:
        label = b["username"] or b["first_name"] or "unknown"
        lines.append(
            f"{b['bot_id']}\t@{label}\t{b['first_name'] or ''}\t"
            f"{b['added_by']}\t{b['added_at'].strftime('%Y-%m-%d')}\t{b['token']}"
        )
    content = "\n".join(lines).encode("utf-8")
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M")
    file = BufferedInputFile(content, filename=f"tokens_{ts}.tsv")
    await callback.message.answer_document(
        file,
        caption=f"🔑 Токены всех ботов ({len(bots)} шт.) — {ts} UTC\n"
        "<b>⚠️ Держите файл в тайне!</b>",
        parse_mode="HTML",
    )


async def _adm_send_users_csv(callback: CallbackQuery, pool: asyncpg.Pool) -> None:
    try:
        rows = await pool.fetch(
            """SELECT mb.added_by, COUNT(DISTINCT mb.bot_id) as bots,
                      s.plan, s.expires_at
               FROM managed_bots mb
               LEFT JOIN subscriptions s ON s.user_id=mb.added_by AND s.is_active=true
               GROUP BY mb.added_by, s.plan, s.expires_at
               ORDER BY mb.added_by"""
        )
    except Exception as e:
        log_exc_swallow(log, "_adm_send_users_csv fetch failed")
        await callback.message.answer(
            f"❌ Ошибка получения данных: <code>{owner_error(e)}</code>",
            parse_mode="HTML",
            reply_markup=terminal_kb(),
        )
        return
    buf = io.StringIO()
    writer = safe_csv_writer(buf)
    writer.writerow(["user_id", "bots_count", "plan", "expires_at"])
    for r in rows:
        writer.writerow(
            [
                r["added_by"],
                r["bots"],
                r["plan"] or "free",
                r["expires_at"].strftime("%Y-%m-%d") if r["expires_at"] else "",
            ]
        )
    content = buf.getvalue().encode("utf-8")
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M")
    file = BufferedInputFile(content, filename=f"users_{ts}.csv")
    await callback.message.answer_document(
        file,
        caption=f"📋 Экспорт пользователей ({len(rows)} чел.) — {ts} UTC",
    )


async def _adm_logs_csv(
    callback: CallbackQuery,
    pool: asyncpg.Pool,
    source: str = "ui",
    status_filter: str | None = None,
) -> None:
    """Выгрузить логи (до 2000 строк) в CSV и отправить файлом."""
    await callback.answer("⏳ Формирую CSV…")
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M")
    buf = io.StringIO()
    writer = safe_csv_writer(buf)

    try:
        if source == "ui":
            rows = await db.get_activity_feed(
                pool,
                status_filter=status_filter,
                limit=2000,
                offset=0,
            )
            writer.writerow(
                ["occurred_at", "owner_id", "event_type", "action",
                 "detail", "status", "error_msg", "duration_ms"]
            )
            for r in rows:
                writer.writerow([
                    r["occurred_at"].strftime("%Y-%m-%d %H:%M:%S") if r.get("occurred_at") else "",
                    r.get("owner_id") or "",
                    r.get("event_type") or "",
                    r.get("action") or "",
                    r.get("detail") or "",
                    r.get("status") or "",
                    r.get("error_msg") or "",
                    r.get("duration_ms") or "",
                ])
            fname = f"logs_ui_{ts}.csv"
            caption = f"📊 UI-логи: {len(rows)} строк — {ts} UTC"
        else:
            rows = await db.get_account_ops_feed(
                pool,
                status_filter=status_filter,
                limit=2000,
                offset=0,
            )
            writer.writerow(
                ["occurred_at", "owner_id", "account_id", "action",
                 "target", "result", "error_msg", "duration_ms", "flood_wait_s"]
            )
            for r in rows:
                writer.writerow([
                    r["occurred_at"].strftime("%Y-%m-%d %H:%M:%S") if r.get("occurred_at") else "",
                    r.get("owner_id") or "",
                    r.get("account_id") or "",
                    r.get("action") or "",
                    r.get("target") or "",
                    r.get("result") or "",
                    r.get("error_msg") or "",
                    r.get("duration_ms") or "",
                    r.get("flood_wait_s") or "",
                ])
            fname = f"logs_tg_ops_{ts}.csv"
            caption = f"⚙️ TG-операции: {len(rows)} строк — {ts} UTC"
    except Exception as exc:
        mark_handled_error(f"adm_logs_csv: {exc}")
        await callback.message.answer(
            f"❌ Ошибка формирования CSV: <code>{owner_error(exc)}</code>",
            parse_mode="HTML",
            reply_markup=terminal_kb(),
        )
        return

    content = buf.getvalue().encode("utf-8-sig")  # utf-8-sig for Excel compatibility
    file = BufferedInputFile(content, filename=fname)
    await callback.message.answer_document(file, caption=caption)


async def _adm_prices(callback: CallbackQuery) -> None:
    import config

    price = config.PLAN_PRICES_USD.get("paid", 29)
    kb = InlineKeyboardBuilder()
    kb.button(
        text=f"✏️ 💎 ПОДПИСКА — ${price}/мес",
        callback_data="adm:price_edit:paid",
    )
    kb.button(text="◀️ Назад", callback_data="adm:main")
    kb.adjust(1)
    await callback.message.edit_text(
        "💰 <b>Цены на подписки</b>\n\n"
        f"💎 Подписка — <b>${price}/мес</b>\n\n"
        "Нажмите чтобы изменить цену.\n"
        "Новая цена применится сразу и сохранится в Railway.",
        parse_mode="HTML",
        reply_markup=kb.as_markup(),
    )


async def _adm_price_edit_ask(
    callback: CallbackQuery, pool: asyncpg.Pool, plan: str
) -> None:
    import config

    emo = {"free": "🆓", "paid": "💎"}.get(plan, "💎")
    cur = config.PLAN_PRICES_USD.get(plan, config.PLAN_PRICES_USD.get("paid", 29))
    kb = InlineKeyboardBuilder()
    kb.button(text="◀️ Отмена", callback_data="adm:prices")
    await callback.message.edit_text(
        f"✏️ <b>Цена {emo} {plan.upper()}</b>\n\n"
        f"Текущая цена: <b>${cur}/мес</b>\n\n"
        "Отправьте новую цену в USD (только число, например <code>15</code>):",
        parse_mode="HTML",
        reply_markup=kb.as_markup(),
    )
    try:
        await pool.execute(
            "INSERT INTO admin_state(admin_id,state,data) VALUES($1,$2,'') "
            "ON CONFLICT(admin_id) DO UPDATE SET state=$2,data=''",
            callback.from_user.id,
            f"price_edit:{plan}",
        )
    except Exception:
        log_exc_swallow(log, "admin_state insert failed for price_edit")


_SWARM_MODE_DESCRIPTIONS = {
    "manual": "🟢 Manual — вы запускаете каждую операцию вручную. Полный контроль, ничего автоматически.",
    "assisted": "🟡 Assisted — система предлагает оптимизации, но вы подтверждаете. Рекомендуется для начала.",
    "autopilot": "🔵 Autopilot — автоматически оптимизирует расписание, очередь и роутинг операций.",
    "growth": "🔴 Growth — агрессивный рост: максимальная скорость операций, больше аккаунтов в параллели.",
    "experiment": "🟣 Experiment — максимальное A/B тестирование, пробует новые стратегии роутинга.",
    "stability": "⚫ Stability — фиксированный роутинг без изменений, приоритет надёжности над скоростью.",
}


async def _adm_swarm_mode(callback: CallbackQuery, pool: asyncpg.Pool) -> None:
    current = await db.get_system_mode(pool)
    kb = InlineKeyboardBuilder()
    for mode, desc in _SWARM_MODE_DESCRIPTIONS.items():
        prefix = "✅ " if mode == current else ""
        short_label = desc.split("—")[0].strip()
        kb.button(text=f"{prefix}{short_label}", callback_data=f"adm:set_mode:{mode}")
    kb.button(text="◀️ Назад", callback_data="adm:section_ai")
    kb.adjust(1)

    current_desc = _SWARM_MODE_DESCRIPTIONS.get(current, current)
    desc_lines = "\n".join(f"  {d}" for d in _SWARM_MODE_DESCRIPTIONS.values())
    await callback.message.edit_text(
        f"⚙️ <b>режим «Роя»</b>\n\n"
        f"Текущий: <b>{current.upper()}</b>\n"
        f"<i>{current_desc.split('—', 1)[-1].strip()}</i>\n\n"
        f"<b>Описание режимов:</b>\n{desc_lines}\n\n"
        "Выберите режим работы системы:",
        parse_mode="HTML",
        reply_markup=kb.as_markup(),
    )


# ── Рассылки: сам вызов, вынесен из handle_admin_message ────────────────────
#
# Раньше выполнялись СРАЗУ по получении текста от админа (0 подтверждений).
# Опасно вдвойне: (1) рассылка — необратимая массовая операция ровно того
# класса, для которого AGENT_PROTOCOL требует канарейку/подтверждение;
# (2) admin_state ничем не отменяется при уходе из меню («◀️ Главное меню
# админки» не чистит строку) — залипшее состояние ловит СЛЕДУЮЩЕЕ сообщение
# админа, каким бы оно ни было (например, обычный вопрос к ИИ-ассистенту), и
# мгновенно шлёт его всем пользователям платформы. Теперь текст только
# готовит предпросмотр (см. handle_admin_message), а эти функции запускаются
# исключительно по явному нажатию «✅ Отправить» (adm:bc_go:*).


async def _do_broadcast_platform(msg: Message, pool: asyncpg.Pool, text: str, seg: str) -> None:
    _seg_conditions = {
        "all":  "COALESCE(is_banned, false) = false",
        "free": "COALESCE(is_banned, false) = false AND (current_plan='free' OR current_plan IS NULL)",
        "paid": "COALESCE(is_banned, false) = false AND current_plan IN ('paid','starter','pro','enterprise')",
    }
    _seg_labels = {
        "all": "все пользователи", "free": "Free", "paid": "Платные",
    }
    where = _seg_conditions.get(seg, _seg_conditions["all"])
    seg_label = _seg_labels.get(seg, seg)
    try:
        users = await pool.fetch(
            f"SELECT user_id FROM platform_users WHERE {where} ORDER BY user_id"
        )
    except Exception:
        users = []
        log_exc_swallow(log, "broadcast fetch users failed")
    sent = 0
    failed = 0
    progress_msg = await msg.answer(
        f"📨 <b>Рассылка</b> [{seg_label}]\n\nВсего: <b>{len(users)}</b>\nОтправляю...",
        parse_mode="HTML",
    )
    for i, u in enumerate(users):
        uid = u["user_id"]
        try:
            await msg.bot.send_message(uid, text, parse_mode="HTML")
            sent += 1
        except Exception:
            failed += 1
            log_exc_swallow(log, "admin broadcast: failed to send", user_id=uid)
        await asyncio.sleep(0.05)
        if (i + 1) % 50 == 0:
            try:
                await progress_msg.edit_text(
                    f"📨 <b>Рассылка</b> [{seg_label}]\n\n"
                    f"Прогресс: <b>{i + 1}</b> / {len(users)}\n"
                    f"✅ Отправлено: <b>{sent}</b> | ❌ Ошибок: <b>{failed}</b>",
                    parse_mode="HTML",
                )
            except Exception as e:
                log.warning('handler error in _do_broadcast_platform: %s', e)
    await msg.answer(
        f"✅ <b>Рассылка завершена</b> [{seg_label}]\n\n"
        f"Всего: <b>{len(users)}</b>\n"
        f"✅ Отправлено: <b>{sent}</b>\n"
        f"❌ Ошибок (заблокировали бота и т.п.): <b>{failed}</b>",
        parse_mode="HTML",
        reply_markup=_admin_main_kb(),
    )


async def _do_broadcast_bots(msg: Message, pool: asyncpg.Pool, http: aiohttp.ClientSession, text: str) -> None:
    from services import bot_api

    try:
        from database.db import fetch_bots as _fetch_bots_adm2
        bots = await _fetch_bots_adm2(
            pool,
            "SELECT bot_id, token, username, first_name FROM managed_bots "
            "WHERE token IS NOT NULL AND token <> '' ORDER BY bot_id"
        )
    except Exception:
        bots = []
        log_exc_swallow(log, "broadcast_bots fetch bots failed")
    if not bots:
        await msg.answer(
            "🤖 Нет управляемых ботов с токенами — рассылать некому.",
            reply_markup=_admin_main_kb(),
        )
        return
    progress_msg = await msg.answer(
        f"🤖 <b>Рассылка через ботов</b>\n\nБотов: <b>{len(bots)}</b>\nОтправляю...",
        parse_mode="HTML",
    )
    sent = 0
    failed = 0
    bots_done = 0
    # Разбивка ошибок по причинам — иначе «786 отправлено / 829 ошибок»
    # выглядит необъяснимо. Большинство «ошибок» при рассылке через ботов —
    # это пользователи, заблокировавшие бота или удалившие аккаунт.
    err_cats = {"blocked": 0, "deactivated": 0, "not_started": 0, "flood": 0, "other": 0}
    # Причину недоставки держим рядом с адресатом: «заблокировал» и «удалился»
    # выводят из аудитории одинаково, но блокировку надо ещё и отметить. Без
    # неё единственным следом остаётся is_active=FALSE, неотличимый от
    # удалённого аккаунта, и фильтры is_blocked=FALSE (воронки, сеть ботов)
    # считают такого человека незаблокированным.
    dead_to_mark: list[tuple[int, int]] = []     # (bot_id, user_id) — удалились
    blocked_to_mark: list[tuple[int, int]] = []  # (bot_id, user_id) — заблокировали
    for b in bots:
        try:
            audience = await pool.fetch(
                "SELECT user_id FROM bot_users "
                "WHERE bot_id=$1 AND COALESCE(is_active,true)=true "
                "AND COALESCE(is_blocked,false)=false "
                # Накрученных сюда не берём: flood_guard помечает их именно
                # затем, чтобы они не попадали в рассылки.
                "AND COALESCE(suspect,false)=false ORDER BY user_id",
                b["bot_id"],
            )
        except Exception:
            audience = []
            log_exc_swallow(log, "broadcast_bots fetch audience failed")
        for u in audience:
            ok, retry, cat = await bot_api.send_message_classified(
                http, b["token"], u["user_id"], text
            )
            if not ok and retry:
                await asyncio.sleep(min(retry, 30))
                ok, _, cat = await bot_api.send_message_classified(
                    http, b["token"], u["user_id"], text
                )
            if ok:
                sent += 1
            else:
                failed += 1
                err_cats[cat if cat in err_cats else "other"] += 1
                # «Мёртвые» подписчики (заблокировали/удалились) — деактивируем,
                # чтобы следующие рассылки их не били и статистика очистилась.
                if cat == "blocked":
                    blocked_to_mark.append((b["bot_id"], u["user_id"]))
                elif cat == "deactivated":
                    dead_to_mark.append((b["bot_id"], u["user_id"]))
            await asyncio.sleep(0.05)
        bots_done += 1
        try:
            await progress_msg.edit_text(
                f"🤖 <b>Рассылка через ботов</b>\n\n"
                f"Ботов обработано: <b>{bots_done}</b> / {len(bots)}\n"
                f"✅ Отправлено: <b>{sent}</b> | ❌ Ошибок: <b>{failed}</b>",
                parse_mode="HTML",
            )
        except Exception as e:
            log.warning('handler error in _do_broadcast_bots: %s', e)
    # Деактивируем мёртвых подписчиков пачкой
    cleaned = 0
    if dead_to_mark:
        try:
            await pool.executemany(
                "UPDATE bot_users SET is_active=FALSE WHERE bot_id=$1 AND user_id=$2",
                dead_to_mark,
            )
            cleaned += len(dead_to_mark)
        except Exception:
            log_exc_swallow(log, "broadcast_bots: deactivate dead users failed")
    if blocked_to_mark:
        try:
            await pool.executemany(
                "UPDATE bot_users SET is_active=FALSE, is_blocked=TRUE "
                "WHERE bot_id=$1 AND user_id=$2",
                blocked_to_mark,
            )
            cleaned += len(blocked_to_mark)
        except Exception:
            log_exc_swallow(log, "broadcast_bots: mark blocked users failed")
    breakdown = (
        f"   • заблокировали бота: <b>{err_cats['blocked']}</b>\n"
        f"   • удалённые аккаунты: <b>{err_cats['deactivated']}</b>\n"
        f"   • не начинали диалог: <b>{err_cats['not_started']}</b>\n"
        + (f"   • флуд-лимит: <b>{err_cats['flood']}</b>\n" if err_cats['flood'] else "")
        + (f"   • прочее: <b>{err_cats['other']}</b>\n" if err_cats['other'] else "")
    )
    await msg.answer(
        f"✅ <b>Рассылка через ботов завершена</b>\n\n"
        f"Ботов: <b>{len(bots)}</b>\n"
        f"✅ Доставлено: <b>{sent}</b>\n"
        f"❌ Не доставлено: <b>{failed}</b>\n{breakdown}"
        + (f"\n🧹 Очищено мёртвых подписчиков: <b>{cleaned}</b>" if cleaned else "")
        + "\n\n<i>«Не доставлено» — это в основном пользователи, "
        "заблокировавшие бота или удалившие аккаунт. Это нормально.</i>",
        parse_mode="HTML",
        reply_markup=_admin_main_kb(),
    )


async def _do_broadcast_channels(msg: Message, pool: asyncpg.Pool, text: str) -> None:
    from services import account_manager

    try:
        channels = await pool.fetch(
            "SELECT DISTINCT ON (mc.channel_id) "
            "mc.channel_id, mc.title, mc.access_hash, "
            "a.session_str, a.device_model, a.system_version, a.app_version, "
            "a.lang_code, a.system_lang_code, a.proxy_id, p.proxy_url "
            "FROM managed_channels mc "
            "JOIN tg_accounts a ON a.id = mc.acc_id "
            "LEFT JOIN user_proxies p ON p.id = a.proxy_id AND p.is_active = TRUE "
            "WHERE a.is_active = TRUE AND a.session_str IS NOT NULL "
            "AND a.session_str <> '' "
            "ORDER BY mc.channel_id, a.id"
        )
    except Exception:
        channels = []
        log_exc_swallow(log, "broadcast_channels fetch failed")
    if not channels:
        await msg.answer(
            "📢 Нет подключённых каналов с живыми аккаунтами — публиковать некуда.",
            reply_markup=_admin_main_kb(),
        )
        return
    progress_msg = await msg.answer(
        f"📢 <b>Публикация в каналы</b>\n\nКаналов: <b>{len(channels)}</b>\nПубликую...",
        parse_mode="HTML",
    )
    sent = 0
    failed = 0
    fail_lines: list[str] = []
    for i, ch in enumerate(channels):
        acc = dict(ch)
        res = await account_manager.post_to_channel(
            ch["session_str"],
            ch["channel_id"],
            text,
            access_hash=int(ch["access_hash"] or 0),
            _acc=acc,
        )
        if res.get("flood_wait"):
            await asyncio.sleep(min(int(res["flood_wait"]), 60))
            res = await account_manager.post_to_channel(
                ch["session_str"],
                ch["channel_id"],
                text,
                access_hash=int(ch["access_hash"] or 0),
                _acc=acc,
            )
        if res.get("msg_id"):
            sent += 1
        else:
            failed += 1
            if len(fail_lines) < 10:
                title = _html.escape((ch["title"] or str(ch["channel_id"]))[:30])
                err = _html.escape(str(res.get("error", "?"))[:60])
                fail_lines.append(f"• {title}: <code>{err}</code>")
        await asyncio.sleep(1.5)
        if (i + 1) % 5 == 0:
            try:
                await progress_msg.edit_text(
                    f"📢 <b>Публикация в каналы</b>\n\n"
                    f"Прогресс: <b>{i + 1}</b> / {len(channels)}\n"
                    f"✅ Опубликовано: <b>{sent}</b> | ❌ Ошибок: <b>{failed}</b>",
                    parse_mode="HTML",
                )
            except Exception as e:
                log.warning('handler error in _do_broadcast_channels: %s', e)
    fail_block = ("\n\n" + "\n".join(fail_lines)) if fail_lines else ""
    await msg.answer(
        f"✅ <b>Публикация в каналы завершена</b>\n\n"
        f"Каналов: <b>{len(channels)}</b>\n"
        f"✅ Опубликовано: <b>{sent}</b>\n"
        f"❌ Ошибок: <b>{failed}</b>{fail_block}",
        parse_mode="HTML",
        reply_markup=_admin_main_kb(),
    )


# ── Message handler for admin FSM states ─────────────────────────────────────


def mask_env_value(value: str) -> str:
    """Значение переменной для показа в чате: начало и конец, середина скрыта.

    Ответ «переменная обновлена» раньше печатал первые 80 символов значения —
    то есть токен бота, ключ ИИ или пароль базы целиком. История чата Telegram
    хранится вечно и синхронизируется на все устройства админа.
    """
    v = value or ""
    if len(v) > 12:
        return v[:4] + "****" + v[-4:]
    return "****" if v else ""


async def _delete_secret_message(message: Message) -> None:
    """Убрать из чата сообщение, в котором админ прислал значение переменной."""
    try:
        await message.delete()
    except Exception:
        log_exc_swallow(log, "env: не удалось удалить сообщение со значением",
                        user_id=message.from_user.id)


@router.message(F.text, StateFilter(None))
async def handle_admin_message(
    message: Message, pool: asyncpg.Pool, http: aiohttp.ClientSession
) -> None:
    if not _is_admin(message.from_user.id):
        return

    # Check admin state
    state_row = await pool.fetchrow(
        "SELECT state, data FROM admin_state WHERE admin_id=$1",
        message.from_user.id,
    )

    if not state_row:
        return

    state = state_row["state"]
    text = message.text.strip()
    if _is_env_action(state) and not _is_permanent_admin(message.from_user.id):
        await message.answer(
            "⛔️ Переменные окружения доступны только постоянным "
            "администраторам (ADMIN_IDS).", reply_markup=cancel_kb())
        return

    try:
        await pool.execute(
            "DELETE FROM admin_state WHERE admin_id=$1", message.from_user.id
        )
    except Exception:
        log_exc_swallow(log, "admin_state delete failed")

    if state in ("broadcast", "broadcast_bots", "broadcast_channels"):
        # Массовая, необратимая, безлимитная рассылка — ТОЛЬКО через явное
        # подтверждение (adm:bc_go:*), никогда напрямую по факту получения
        # текста. Раньше текст сразу уходил всем; залипшее admin_state (после
        # ухода из меню, которое его не чистит) превращало СЛЕДУЮЩЕЕ сообщение
        # админа — любое, хоть реплику ИИ-ассистенту — в мгновенную рассылку
        # по всей платформе без единого запроса подтверждения.
        seg = (state_row["data"] or "all") if state == "broadcast" else ""
        seg_label = {"all": "все пользователи платформы", "free": "Free",
                     "paid": "Платные"}.get(seg, seg)
        kind_label = {
            "broadcast": f"платформе [{seg_label}]",
            "broadcast_bots": "аудиториям всех управляемых ботов",
            "broadcast_channels": "во все подключённые каналы/группы",
        }[state]
        import json as _json
        try:
            await pool.execute(
                "INSERT INTO admin_state(admin_id, state, data) VALUES($1,$2,$3) "
                "ON CONFLICT(admin_id) DO UPDATE SET state=$2,data=$3",
                message.from_user.id, f"{state}:confirm",
                _json.dumps({"text": text, "seg": seg}),
            )
        except Exception:
            log_exc_swallow(log, "admin_state insert failed for broadcast confirm")
            await message.answer("❌ Не удалось подготовить рассылку — попробуйте ещё раз.", reply_markup=terminal_kb())
            return
        kb = InlineKeyboardBuilder()
        kb.button(text="✅ Отправить", callback_data=f"adm:bc_go:{state}")
        kb.button(text="❌ Отмена", callback_data="adm:bc_cancel")
        kb.adjust(2)
        await message.answer(
            f"📨 <b>Предпросмотр — {kind_label}</b>\n\n{_html.escape(text)}\n\nОтправить?",
            parse_mode="HTML",
            reply_markup=kb.as_markup(),
        )

    elif state == "block":
        try:
            uid = int(text)
        except ValueError:
            await message.answer("❌ Нужен числовой ID пользователя, например 123456789. Отправьте ещё раз.", reply_markup=_admin_main_kb())
        else:
            try:
                await db.ban_user(pool, uid, message.from_user.id, "Забанен администратором")
                await message.answer(
                    f"🚫 Пользователь <code>{uid}</code> заблокирован.",
                    parse_mode="HTML",
                    reply_markup=_admin_main_kb(),
                )
                try:
                    await message.bot.send_message(
                        uid,
                        "🚫 <b>Ваш аккаунт был заблокирован администратором.</b>\n\n"
                        "Если вы считаете это ошибкой, обратитесь в поддержку.",
                        parse_mode="HTML",
                    )
                except Exception:
                    log_exc_swallow(log, "Не удалось уведомить пользователя о бане", user_id=uid)
            except Exception as e:
                log.warning("block execute failed: %s", e)
                await message.answer(
                    f"❌ Ошибка БД: <code>{owner_error(e)}</code>",
                    parse_mode="HTML",
                    reply_markup=_admin_main_kb(),
                )

    elif state == "unblock":
        try:
            uid = int(text)
        except ValueError:
            await message.answer("❌ Нужен числовой ID пользователя, например 123456789. Отправьте ещё раз.", reply_markup=_admin_main_kb())
        else:
            try:
                await db.unban_user(pool, uid, message.from_user.id)
                await message.answer(
                    f"✅ Пользователь <code>{uid}</code> разблокирован.",
                    parse_mode="HTML",
                    reply_markup=_admin_main_kb(),
                )
                try:
                    await message.bot.send_message(
                        uid,
                        "✅ <b>Ваш аккаунт был разблокирован.</b>\n\n"
                        "Доступ к платформе восстановлен. Используйте /menu для начала работы.",
                        parse_mode="HTML",
                    )
                except Exception:
                    log_exc_swallow(log, "Не удалось уведомить пользователя о разбане", user_id=uid)
            except Exception as e:
                log.warning("unblock execute failed: %s", e)
                await message.answer(
                    f"❌ Ошибка БД: <code>{owner_error(e)}</code>",
                    parse_mode="HTML",
                    reply_markup=_admin_main_kb(),
                )

    elif state == "delete_user":
        try:
            uid = int(text)
        except ValueError:
            await message.answer("❌ Нужен числовой ID пользователя, например 123456789. Отправьте ещё раз.", reply_markup=_admin_main_kb())
        else:
            try:
                bot_ids = await pool.fetch(
                    "SELECT bot_id FROM managed_bots WHERE added_by=$1", uid
                )
                for b in bot_ids:
                    try:
                        await pool.execute(
                            "DELETE FROM managed_bots WHERE bot_id=$1", b["bot_id"]
                        )
                    except Exception:
                        log_exc_swallow(log, "delete managed_bot failed", user_id=uid)
                try:
                    await pool.execute("DELETE FROM subscriptions WHERE user_id=$1", uid)
                except Exception:
                    log_exc_swallow(log, "delete subscriptions failed", user_id=uid)
                try:
                    await pool.execute("DELETE FROM payments WHERE user_id=$1", uid)
                except Exception:
                    log_exc_swallow(log, "delete payments failed", user_id=uid)
                await message.answer(
                    f"🗑 Данные пользователя <code>{uid}</code> удалены "
                    f"({len(bot_ids)} ботов).",
                    parse_mode="HTML",
                    reply_markup=_admin_main_kb(),
                )
            except Exception as e:
                log.warning("delete_user fetch failed: %s", e)
                await message.answer(
                    f"❌ Ошибка БД: <code>{owner_error(e)}</code>",
                    parse_mode="HTML",
                    reply_markup=_admin_main_kb(),
                )

    elif state == "grant":
        try:
            from bot.utils.subscription import coerce_plan as _coerce_plan

            parts = text.split()
            uid = int(parts[0])
            plan = _coerce_plan(parts[1].lower())
            if plan == "free":
                raise ValueError("bad plan")
            months = int(parts[2]) if len(parts) > 2 else 1
            months = max(1, min(months, 1200))  # cap: 1–1200 месяцев (100 лет)
        except (ValueError, IndexError):
            await message.answer(
                "❌ Формат: <code>USER_ID план месяцев</code>\n"
                "Пример: <code>123456 paid 3</code>",
                parse_mode="HTML",
                reply_markup=_admin_main_kb(),
            )
        else:
            try:
                # Единая точка выдачи: пишет subscriptions + platform_users +
                # фиксирует подтверждённую оплату (выручка) + audit log.
                await db.grant_plan_to_user(
                    pool, uid, message.from_user.id, plan, months
                )
                try:
                    from bot.utils.subscription import invalidate_plan_cache

                    invalidate_plan_cache(uid)
                except Exception:
                    log_exc_swallow(log, "grant: invalidate_plan_cache failed")
            except Exception as e:
                log.warning("grant execute failed: %s", e)
                await message.answer(
                    f"❌ Ошибка БД: <code>{owner_error(e)}</code>",
                    parse_mode="HTML",
                    reply_markup=_admin_main_kb(),
                )
            else:
                try:
                    row = await pool.fetchrow(
                        "SELECT expires_at FROM subscriptions WHERE user_id=$1", uid
                    )
                    expires = row["expires_at"] if row else None
                except Exception:
                    expires = None
                    log_exc_swallow(log, "grant fetchrow expires failed")
                await message.answer(
                    f"✅ Подписка <b>{plan.upper()}</b> выдана пользователю "
                    f"<code>{uid}</code> на {months} мес.",
                    parse_mode="HTML",
                    reply_markup=_admin_main_kb(),
                )
                try:
                    await message.bot.send_message(
                        uid,
                        f"🎁 <b>Подарок!</b>\n\nВам активирована подписка "
                        f"<b>{plan.upper()}</b> на {months} месяц(ев).\n"
                        + (f"Действует до {expires.strftime('%d.%m.%Y')}." if expires else ""),
                        parse_mode="HTML",
                    )
                except Exception:
                    log_exc_swallow(
                        log,
                        "Не удалось уведомить пользователя о выдаче подписки",
                        user_id=uid,
                    )

    elif state == "find":
        try:
            uid = int(text)
        except ValueError:
            await message.answer("❌ Нужен числовой ID пользователя, например 123456789. Отправьте ещё раз.", reply_markup=_admin_main_kb())
        else:
            try:
                bots = await pool.fetch(
                    "SELECT bot_id, username, first_name FROM managed_bots WHERE added_by=$1",
                    uid,
                )
            except Exception:
                bots = []
                log_exc_swallow(log, "find fetch bots failed", user_id=uid)
            try:
                sub = await pool.fetchrow(
                    "SELECT plan, expires_at FROM subscriptions "
                    "WHERE user_id=$1 AND is_active=true AND expires_at > now()",
                    uid,
                )
            except Exception:
                sub = None
                log_exc_swallow(log, "find fetchrow sub failed", user_id=uid)
            plan_info = (
                f"{sub['plan'].upper()} до {sub['expires_at'].strftime('%d.%m.%Y')}"
                if sub
                else "FREE"
            )
            bot_lines = []
            for b in bots[:10]:
                label = _html.escape(f"@{b['username']}" if b["username"] else (b["first_name"] or "unnamed"))
                bot_lines.append(f"  • {label} (<code>{b['bot_id']}</code>)")
            body = "\n".join(bot_lines) if bot_lines else "  Нет ботов"
            await message.answer(
                f"🔍 <b>Пользователь <code>{uid}</code></b>\n\n"
                f"Подписка: <b>{plan_info}</b>\n"
                f"Ботов: <b>{len(bots)}</b>\n\n"
                f"{body}",
                parse_mode="HTML",
                reply_markup=_admin_main_kb(),
            )

    elif state == "bulk_grant":
        lines = [l.strip() for l in text.splitlines() if l.strip()]
        ok_list, fail_list = [], []
        for line in lines:
            parts = line.split()
            if len(parts) < 2:
                fail_list.append(f"⚠️ Формат: {line[:30]}")
                continue
            try:
                uid = int(parts[0])
                plan = parts[1].lower()
                months = int(parts[2]) if len(parts) > 2 else 1
                months = max(1, min(months, 1200))
                from bot.utils.subscription import coerce_plan as _coerce_plan2

                plan = _coerce_plan2(plan)
                if plan == "free":
                    raise ValueError("bad plan")
            except (ValueError, IndexError) as e:
                fail_list.append(f"❌ {line[:30]}: {e}")
                continue
            try:
                # Bulk = промо-подарки: без записи оплаты (record_payment=False),
                # но через единую точку → platform_users + subscriptions + audit.
                await db.grant_plan_to_user(
                    pool,
                    uid,
                    message.from_user.id,
                    plan,
                    months,
                    record_payment=False,
                )
                try:
                    from bot.utils.subscription import invalidate_plan_cache

                    invalidate_plan_cache(uid)
                except Exception:
                    log_exc_swallow(log, "bulk_grant: invalidate_plan_cache failed")
                ok_list.append(f"✅ {uid} → {plan.upper()} {months}м.")
                try:
                    await message.bot.send_message(
                        uid,
                        f"🎁 <b>Подарок!</b> Вам активирована подписка <b>{plan.upper()}</b> "
                        f"на {months} мес.",
                        parse_mode="HTML",
                    )
                except Exception:
                    log_exc_swallow(
                        log,
                        "Не удалось уведомить пользователя о массовой выдаче подписки",
                        user_id=uid,
                    )
            except Exception as e:
                log.warning("bulk_grant execute failed for uid=%s: %s", uid, e)
                fail_list.append(f"❌ {line[:30]}: DB error")
        result_lines = ok_list[:20] + fail_list[:10]
        await message.answer(
            f"💰 <b>Массовая выдача завершена</b>\n\n"
            f"Успешно: <b>{len(ok_list)}</b>, ошибок: <b>{len(fail_list)}</b>\n\n"
            + "\n".join(result_lines),
            parse_mode="HTML",
            reply_markup=_admin_main_kb(),
        )

    elif state == "revoke":
        try:
            uid = int(text.strip())
            await db.revoke_plan_from_user(pool, uid, message.from_user.id)
            await message.answer(
                f"❌ Подписка отозвана у пользователя <code>{uid}</code>.\n"
                f"Пользователь переведён на <b>бесплатный</b> план.",
                parse_mode="HTML",
                reply_markup=_admin_main_kb(),
            )
            try:
                await message.bot.send_message(
                    uid,
                    "ℹ️ <b>Ваша подписка была отозвана администратором.</b>\n\n"
                    "Вы переведены на бесплатный план.\n"
                    "Для восстановления доступа оформите подписку: /menu → ⚙️ Настройки → 💳 Подписка",
                    parse_mode="HTML",
                )
            except Exception:
                log_exc_swallow(
                    log,
                    "Не удалось уведомить пользователя об отзыве подписки",
                    user_id=uid,
                )
        except ValueError:
            await message.answer("❌ Нужен числовой ID пользователя, например 123456789. Отправьте ещё раз.", reply_markup=_admin_main_kb())

    elif state == "strike_grant":
        try:
            target_uid = int(text.strip())
        except ValueError:
            await message.answer("❌ Нужен числовой ID пользователя, например 123456789. Отправьте ещё раз.", reply_markup=_admin_main_kb())
        else:
            try:
                from bot.handlers.strike import _ensure_table

                await _ensure_table(pool)
                await pool.execute(
                    "INSERT INTO strike_access (user_id, granted_by) VALUES ($1, $2) "
                    "ON CONFLICT (user_id) DO NOTHING",
                    target_uid,
                    message.from_user.id,
                )
                await message.answer(
                    f"⚔️ <b>доступ к жалобам активирован</b>\n\n"
                    f"Пользователь <code>{target_uid}</code> теперь имеет доступ к модулю «Массовые жалобы».",
                    parse_mode="HTML",
                    reply_markup=_admin_main_kb(),
                )
                try:
                    await message.bot.send_message(
                        target_uid,
                        "⚔️ <b>Модуль «Массовые жалобы» активирован!</b>\n\n"
                        "Администратор предоставил вам доступ к модулю «Массовые жалобы».\n"
                        "Откройте меню для использования.",
                        parse_mode="HTML",
                    )
                except Exception:
                    log_exc_swallow(
                        log,
                        "Не удалось уведомить пользователя о выдаче доступа к жалобам",
                        user_id=target_uid,
                    )
            except Exception as e:
                log.warning("strike_grant execute failed: %s", e)
                await message.answer(
                    f"❌ Ошибка БД: <code>{owner_error(e)}</code>",
                    parse_mode="HTML",
                    reply_markup=_admin_main_kb(),
                )

    elif state == "strike_revoke":
        try:
            target_uid = int(text.strip())
            await db.revoke_strike_access(pool, target_uid, message.from_user.id)
            await message.answer(
                f"⚔️ <b>доступ к жалобам отозван</b>\n\n"
                f"У пользователя <code>{target_uid}</code> больше нет доступа к модулю «Массовые жалобы».",
                parse_mode="HTML",
                reply_markup=_admin_main_kb(),
            )
            try:
                await message.bot.send_message(
                    target_uid,
                    "ℹ️ <b>Доступ к жалобам был отозван администратором.</b>\n\n"
                    "Для получения доступа обратитесь к администратору.",
                    parse_mode="HTML",
                )
            except Exception:
                log_exc_swallow(
                    log,
                    "Не удалось уведомить пользователя об отзыве доступа к жалобам",
                    user_id=target_uid,
                )
        except ValueError:
            await message.answer("❌ Нужен числовой ID пользователя, например 123456789. Отправьте ещё раз.", reply_markup=_admin_main_kb())

    elif state == "logs_find_user":
        try:
            target_uid = int(text.strip())
        except ValueError:
            await message.answer(
                "❌ Нужен числовой Telegram ID, например 123456789. Отправьте ещё раз.", reply_markup=_admin_main_kb()
            )
            return
        kb = InlineKeyboardBuilder()
        kb.button(text="🖱 UI-события", callback_data=f"adm:logs_uid:{target_uid}")
        kb.button(text="⚙️ TG-операции", callback_data="adm:logs_p:ops:none:0")
        kb.button(text="◀️ Логи", callback_data="adm:logs")
        kb.adjust(2, 1)
        await message.answer(
            f"🔍 Показываю логи для uid <code>{target_uid}</code>:",
            parse_mode="HTML",
            reply_markup=kb.as_markup(),
        )

    elif state == "cleanup":
        if text.strip().upper() != "CLEAN":
            await message.answer(
                "❌ Отменено (введите CLEAN для подтверждения).",
                reply_markup=_admin_main_kb(),
            )
            return
        try:
            flood_del = (
                await pool.fetchval(
                    "WITH d AS (DELETE FROM account_flood_log WHERE created_at < now() - INTERVAL '30 days' RETURNING 1) SELECT COUNT(*) FROM d"
                )
                or 0
            )
        except Exception as e:
            log.warning('handler error in handle_admin_message: %s', e)
            flood_del = 0
        try:
            ops_del = (
                await pool.fetchval(
                    # partial/cancelled — те же терминальные статусы (op_status.py);
                    # без них их строки не вычищались никогда.
                    "WITH d AS (DELETE FROM operation_queue oq "
                    "WHERE oq.status IN ('done','partial','failed','cancelled') "
                    "AND oq.finished_at < now() - INTERVAL '7 days'"
                    + db.BROADCAST_STOP_SOURCE_RETENTION_SQL
                    + " RETURNING 1) SELECT COUNT(*) FROM d"
                )
                or 0
            )
        except Exception as e:
            log.warning('handler error in handle_admin_message: %s', e)
            ops_del = 0
        try:
            audit_del = (
                await pool.fetchval(
                    "WITH d AS (DELETE FROM operation_audit WHERE occurred_at < now() - INTERVAL '30 days' RETURNING 1) SELECT COUNT(*) FROM d"
                )
                or 0
            )
        except Exception as e:
            log.warning('handler error in handle_admin_message: %s', e)
            audit_del = 0
        try:
            dm_del = (
                await pool.fetchval(
                    "WITH d AS (DELETE FROM dm_campaign_log WHERE sent_at < now() - INTERVAL '90 days' RETURNING 1) SELECT COUNT(*) FROM d"
                )
                or 0
            )
        except Exception as e:
            log.warning('handler error in handle_admin_message: %s', e)
            dm_del = 0
        try:
            act_del = (
                await pool.fetchval(
                    "WITH d AS (DELETE FROM activity_log WHERE occurred_at < now() - INTERVAL '14 days' RETURNING 1) SELECT COUNT(*) FROM d"
                )
                or 0
            )
        except Exception as e:
            log.warning('handler error in handle_admin_message: %s', e)
            act_del = 0
        await message.answer(
            f"🧹 <b>Очистка завершена</b>\n\n"
            f"• Флуд-логов удалено: <b>{flood_del}</b>\n"
            f"• Операций удалено: <b>{ops_del}</b>\n"
            f"• Аудит-записей удалено: <b>{audit_del}</b>\n"
            f"• DM-логов удалено: <b>{dm_del}</b>\n"
            f"• Activity-логов удалено: <b>{act_del}</b>",
            parse_mode="HTML",
            reply_markup=_admin_main_kb(),
        )

    elif state.startswith("price_edit:"):
        plan = state.split(":", 1)[1]
        try:
            price = int(text.strip().replace("$", "").replace(" ", ""))
            if price < 1 or price > 9999:
                raise ValueError
            import config

            config.PLAN_PRICES_USD[plan] = price
            os.environ[f"PRICE_{plan.upper()}"] = str(price)
            try:
                async with aiohttp.ClientSession() as tmp:
                    await railway_api.set_variable(
                        tmp, f"PRICE_{plan.upper()}", str(price)
                    )
                note = "Сохранено в Railway."
            except Exception as e:
                log.warning('handler error in handle_admin_message: %s', e)
                note = "⚠️ Railway не настроен — цена активна до перезапуска."
            await message.answer(
                f"✅ Цена <b>{plan.upper()}</b> обновлена: <b>${price}/мес</b>\n\n{note}",
                parse_mode="HTML",
                reply_markup=_admin_main_kb(),
            )
        except ValueError:
            await message.answer(
                "❌ Введите целое число от 1 до 9999", reply_markup=_admin_main_kb()
            )

    elif state.startswith("env_edit:"):
        key = state.split(":", 1)[1]
        await _delete_secret_message(message)
        # Bootstrap fix: update in-process FIRST so API call uses the new token
        old_val = os.environ.get(key)
        os.environ[key] = text
        async with aiohttp.ClientSession() as tmp_http:
            try:
                await railway_api.set_variable(tmp_http, key, text)
                _safe_val = _html.escape(mask_env_value(text))
                await message.answer(
                    f"✅ <b>Переменная обновлена</b>\n\n"
                    f"<code>{_html.escape(key)}</code> = <code>{_safe_val}</code>\n\n"
                    "Railway начнёт переразворачивание автоматически.",
                    parse_mode="HTML",
                    reply_markup=_admin_main_kb(),
                )
            except Exception as e:
                log.warning('handler error in handle_admin_message: %s', e)
                err_str = str(e)
                # Keep in-process value for RAILWAY_TOKEN bootstrap (so next call works),
                # but revert everything else on failure to avoid inconsistent state
                if key != "RAILWAY_TOKEN":
                    if old_val is not None:
                        os.environ[key] = old_val
                    else:
                        os.environ.pop(key, None)
                hint = ""
                if "Not Authorized" in err_str or "Unauthorized" in err_str or "401" in err_str:
                    hint = (
                        "\n\n<b>Причина:</b> RAILWAY_TOKEN не задан или недействителен.\n\n"
                        "<b>Как исправить:</b>\n"
                        "1. railway.com → Account Settings → Tokens → Create Token\n"
                        "2. Railway Dashboard → Variables → добавьте <code>RAILWAY_TOKEN</code>\n"
                        "3. Также добавьте <code>RAILWAY_PROJECT_ID</code> (UUID из URL проекта)\n\n"
                        "⚠️ После добавления Railway перезапустит сервис (~1 мин)"
                    )
                    if key == "RAILWAY_TOKEN":
                        hint += (
                            "\n\n💡 Токен сохранён локально до перезапуска. "
                            "Добавьте его вручную в Railway Dashboard → Variables чтобы зафиксировать."
                        )
                await message.answer(
                    f"❌ <b>Ошибка Railway API</b>\n\n<code>{_html.escape(err_str[:300])}</code>{hint}",
                    parse_mode="HTML",
                    reply_markup=_admin_main_kb(),
                )

    elif state == "env_add":
        parts = text.split(None, 1)
        if len(parts) != 2:
            await message.answer(
                "❌ Неверный формат. Нужно: <code>КЛЮЧ значение</code>",
                parse_mode="HTML",
                reply_markup=_admin_main_kb(),
            )
            return
        key, val = parts[0].upper(), parts[1]
        await _delete_secret_message(message)
        old_env_val = os.environ.get(key)
        os.environ[key] = val
        async with aiohttp.ClientSession() as tmp_http:
            try:
                await railway_api.set_variable(tmp_http, key, val)
                _safe_val = _html.escape(mask_env_value(val))
                await message.answer(
                    f"✅ <b>Переменная добавлена</b>\n\n"
                    f"<code>{_html.escape(key)}</code> = <code>{_safe_val}</code>\n\n"
                    "Railway начнёт переразворачивание автоматически.",
                    parse_mode="HTML",
                    reply_markup=_admin_main_kb(),
                )
            except Exception as e:
                log.warning('handler error in handle_admin_message: %s', e)
                err_str = str(e)
                if key != "RAILWAY_TOKEN":
                    if old_env_val is not None:
                        os.environ[key] = old_env_val
                    else:
                        os.environ.pop(key, None)
                hint = ""
                if "Not Authorized" in err_str or "Unauthorized" in err_str or "401" in err_str:
                    hint = (
                        "\n\n<b>Причина:</b> RAILWAY_TOKEN не задан или недействителен.\n\n"
                        "<b>Как исправить:</b>\n"
                        "1. railway.com → Account Settings → Tokens → Create Token\n"
                        "2. Railway Dashboard → Variables → добавьте <code>RAILWAY_TOKEN</code>\n"
                        "3. Также добавьте <code>RAILWAY_PROJECT_ID</code> (UUID из URL проекта)\n\n"
                        "⚠️ После добавления Railway перезапустит сервис (~1 мин)"
                    )
                await message.answer(
                    f"❌ <b>Ошибка Railway API</b>\n\n<code>{_html.escape(err_str[:300])}</code>{hint}",
                    parse_mode="HTML",
                    reply_markup=_admin_main_kb(),
                )


# ── Railway env var management helpers ────────────────────────────────────────


async def _adm_env_list(callback: CallbackQuery, http: aiohttp.ClientSession) -> None:
    if not railway_api.is_configured():
        await callback.message.edit_text(
            "🔑 <b>Переменные Railway</b>\n\n"
            "⚠️ Railway API не настроен.\n\n"
            "Добавьте <b>2 переменные</b> вручную в Railway Dashboard → Variables:\n\n"
            "1. <code>RAILWAY_TOKEN</code>\n"
            "   → railway.com/account → Tokens → Create Token\n\n"
            "2. <code>RAILWAY_PROJECT_ID</code>\n"
            "   → UUID из URL вашего проекта:\n"
            "   <code>railway.com/project/<b>ВОТ-ЭТОТ-UUID</b></code>\n\n"
            "Service ID и Environment ID определятся <b>автоматически</b>.\n\n"
            "После добавления этих 2 переменных — управление всеми остальными будет здесь.",
            parse_mode="HTML",
            reply_markup=_back_kb(),
        )
        return

    vars_online: dict[str, str] | None = None
    api_error: str = ""
    try:
        vars_online = await railway_api.list_variables(http)
    except Exception as e:
        log.warning('handler error in _adm_env_list: %s', e)
        api_error = str(e)

    if api_error:
        is_auth_error = any(
            x in api_error for x in ("Not Authorized", "Unauthorized", "401", "403")
        )
        if is_auth_error:
            hint = (
                "⚠️ <b>RAILWAY_TOKEN недействителен.</b>\n\n"
                "Редактирование переменных через бот недоступно до обновления токена.\n\n"
                "<b>Как исправить:</b>\n"
                "1. railway.com → Account → Tokens → Create Token\n"
                "2. Railway Dashboard → Variables → обновите <code>RAILWAY_TOKEN</code>\n"
                "3. После перезапуска сервиса (~1 мин) всё заработает.\n\n"
                "⬇️ Кнопки ниже работают — нажмите нужную переменную:"
            )
        else:
            hint = f"⚠️ Ошибка Railway API: <code>{_html.escape(str(api_error)[:200])}</code>\n\nПоказаны локальные значения:"
        await callback.message.edit_text(
            f"🔑 <b>Переменные Railway</b>\n\n{hint}",
            parse_mode="HTML",
            reply_markup=_env_list_kb(None),
        )
        return

    total = len(vars_online)
    await callback.message.edit_text(
        f"🔑 <b>Переменные окружения (Railway)</b>\n\n"
        f"Всего переменных в Railway: <b>{total}</b>\n\n"
        f"Нажмите на переменную чтобы изменить или удалить её.\n"
        f"➕ Добавить переменную — любой ключ и значение.\n\n"
        f"После изменения Railway автоматически перезапустит сервис (~1 мин).\n\n"
        f"✅ = задана   ❌ = не задана",
        parse_mode="HTML",
        reply_markup=_env_list_kb(vars_online),
    )


async def _adm_env_edit_ask(
    callback: CallbackQuery, pool: asyncpg.Pool, key: str
) -> None:
    label = next((l for k, l in _ENV_VARS if k == key), key)
    cur_val = os.getenv(key, "")
    masked = ""
    if cur_val:
        if len(cur_val) > 8:
            masked = cur_val[:4] + "****" + cur_val[-4:]
        else:
            masked = "****"

    kb = InlineKeyboardBuilder()
    kb.button(text="🗑 Удалить переменную", callback_data=f"adm:env_del:{key}")
    kb.button(text="◀️ Назад", callback_data="adm:env_list")
    kb.adjust(1)

    # Special hint for ADMIN_IDS — show user's own ID
    extra_hint = ""
    if key == "ADMIN_IDS":
        uid = callback.from_user.id
        extra_hint = (
            f"\n💡 <b>Ваш Telegram ID:</b> <code>{uid}</code>\n"
            "Введите через запятую если нужно несколько: "
            f"<code>{uid},другой_id</code>\n"
            "После сохранения кнопка ⚙️ Админка появится в главном меню."
        )
    elif key == "RAILWAY_TOKEN":
        extra_hint = (
            "\n💡 Получить: railway.com → Account Settings → Tokens → Create Token"
        )
    elif key == "RAILWAY_PROJECT_ID":
        extra_hint = "\n💡 UUID из URL проекта: railway.com/project/<b>ВОТ-ЭТО</b>"
    elif key in ("TON_WALLET", "TRON_WALLET"):
        extra_hint = "\n💡 После сохранения кнопка оплаты появится в /subscription"

    await callback.message.edit_text(
        f"✏️ <b>{label}</b>\n\n"
        f"Ключ: <code>{key}</code>\n"
        f"Текущее значение: <code>{masked if masked else 'не задано'}</code>\n"
        f"{extra_hint}\n\n"
        "Отправьте новое значение следующим сообщением:",
        parse_mode="HTML",
        reply_markup=kb.as_markup(),
    )
    try:
        await pool.execute(
            "INSERT INTO admin_state(admin_id,state,data) VALUES($1,$2,'') "
            "ON CONFLICT(admin_id) DO UPDATE SET state=$2,data=''",
            callback.from_user.id,
            f"env_edit:{key}",
        )
    except Exception:
        log_exc_swallow(log, "admin_state insert failed for env_edit")


async def _adm_env_delete(
    callback: CallbackQuery, http: aiohttp.ClientSession, key: str
) -> None:
    try:
        await railway_api.delete_variable(http, key)
        os.environ.pop(key, None)
        await _adm_env_list(callback, http)
    except Exception as e:
        log.warning('handler error in _adm_env_delete: %s', e)
        await callback.message.edit_text(
            f"❌ Ошибка удаления {_html.escape(key)}: {owner_error(e)}",
            parse_mode="HTML",
            reply_markup=_back_kb(),
        )


# ── Platform operations analytics ────────────────────────────────────────────


async def _adm_platform_ops(callback: CallbackQuery, pool: asyncpg.Pool) -> None:
    """Платформенная аналитика по операциям всех пользователей."""
    try:
        total_ops = await pool.fetchval("SELECT COUNT(*) FROM operation_queue") or 0
        running = (
            await pool.fetchval(
                "SELECT COUNT(*) FROM operation_queue WHERE status='running'"
            )
            or 0
        )
        pending = (
            await pool.fetchval(
                "SELECT COUNT(*) FROM operation_queue WHERE status='pending'"
            )
            or 0
        )
        done_today = (
            await pool.fetchval(
                "SELECT COUNT(*) FROM operation_queue WHERE status='done' "
                "AND finished_at > now() - INTERVAL '24 hours'"
            )
            or 0
        )
        failed_today = (
            await pool.fetchval(
                "SELECT COUNT(*) FROM operation_queue WHERE status='failed' "
                "AND finished_at > now() - INTERVAL '24 hours'"
            )
            or 0
        )
        top_ops = await pool.fetch(
            """SELECT op_type, COUNT(*) AS cnt
               FROM operation_queue
               WHERE created_at > now() - INTERVAL '7 days'
               GROUP BY op_type ORDER BY cnt DESC LIMIT 5"""
        )
        total_floods = (
            await pool.fetchval(
                "SELECT COUNT(*) FROM account_flood_log WHERE created_at > now() - INTERVAL '24 hours'"
            )
            or 0
        )
        active_accounts = (
            await pool.fetchval(
                "SELECT COUNT(DISTINCT owner_id) FROM tg_accounts WHERE is_active=true"
            )
            or 0
        )
        dm_sent = (
            await pool.fetchval(
                "SELECT COUNT(*) FROM dm_campaign_log WHERE status='sent' "
                "AND sent_at > now() - INTERVAL '24 hours'"
            )
            or 0
        )
    except Exception as e:
        log.warning('handler error in _adm_platform_ops: %s', e)
        await callback.message.edit_text(
            f"❌ Ошибка получения данных: {owner_error(e)}",
            parse_mode="HTML",
            reply_markup=_back_kb(),
        )
        return

    lines = [
        "📈 <b>Платформенная аналитика операций</b>\n",
        f"🔵 Активных операций: <b>{running}</b>",
        f"⏳ В очереди: <b>{pending}</b>",
        f"✅ Завершено за 24ч: <b>{done_today}</b>",
        f"❌ Ошибок за 24ч: <b>{failed_today}</b>",
        f"⚡ Всего операций: <b>{total_ops}</b>",
        "",
        f"📊 Флудов за 24ч: <b>{total_floods}</b>",
        f"👤 Активных владельцев: <b>{active_accounts}</b>",
        f"📨 DM-сообщений за 24ч: <b>{dm_sent}</b>",
    ]
    if top_ops:
        lines.append("\n🔝 <b>Топ операций (7 дней):</b>")
        for row in top_ops:
            lines.append(f"• {_html.escape(op_name(row['op_type'], None))}: <b>{row['cnt']}</b>")

    # ML Pacing Engine health — адаптивный темп на основе истории флудов/банов
    try:
        from services.pacing_engine import get_pacing_engine

        _eng = get_pacing_engine()
        _st = _eng.get_stats()
        if _st.get("total", 0) > 0:
            _mult = _eng.get_multiplier()
            _pause = "⏸ ДА" if _eng.should_pause() else "▶️ нет"
            lines.append("\n🧠 <b>ML-темп (адаптивный движок):</b>")
            lines.append(
                f"• Множитель задержки: <b>×{_mult:.2f}</b> · автопауза: {_pause}"
            )
            lines.append(
                f"• Успех: <b>{_st.get('success_rate', 0)}%</b> "
                f"(флуды {_st.get('flood', 0)} · баны {_st.get('ban', 0)} · "
                f"выборка {_st.get('total', 0)})"
            )
        else:
            lines.append(
                "\n🧠 <b>ML-темп:</b> набирает статистику (нужно ≥10 операций)"
            )
    except Exception as e:
        log.warning('handler error in _adm_platform_ops: %s', e)

    await callback.message.edit_text(
        "\n".join(lines), parse_mode="HTML", reply_markup=_back_kb()
    )


# ── Error Reports Admin UI ────────────────────────────────────────────────────

_ERR_STATUS_LABELS: dict[str, str] = {
    "new": "🆕 Новые",
    "viewing": "👁 Просматриваются",
    "fixing": "🔧 В работе",
    "fixed": "✅ Исправлены",
    "duplicate": "🔄 Дубликаты",
}
_PAGE_SIZE = 8


def _error_reports_kb(
    reports: list,
    page: int,
    status: str,
    total: int,
) -> object:
    kb = InlineKeyboardBuilder()

    # Фильтр по статусу
    for st, label in _ERR_STATUS_LABELS.items():
        marker = "▶ " if st == status else ""
        kb.button(
            text=f"{marker}{label}", callback_data=f"adm:error_reports:{page}:{st}"
        )
    kb.adjust(3)

    # Список отчётов
    for r in reports:
        r["created_at"].strftime("%d.%m %H:%M") if r.get("created_at") else "?"
        user_label = f"@{r['username']}" if r.get("username") else f"id{r['user_id']}"
        desc_short = (r["description"] or "")[:28].replace("\n", " ")
        kb.button(
            text=f"#{r['id']} {user_label} — {desc_short}",
            callback_data=f"adm:error_report:{r['id']}",
        )
    kb.adjust(1)

    # Пагинация
    nav_btns: list[dict] = []
    if page > 0:
        nav_btns.append(
            {
                "text": "◀ Пред.",
                "callback_data": f"adm:error_reports:{page - 1}:{status}",
            }
        )
    if (page + 1) * _PAGE_SIZE < total:
        nav_btns.append(
            {
                "text": "След. ▶",
                "callback_data": f"adm:error_reports:{page + 1}:{status}",
            }
        )
    for btn in nav_btns:
        kb.button(text=btn["text"], callback_data=btn["callback_data"])
    if nav_btns:
        kb.adjust(len(nav_btns))

    kb.button(text="📊 Частые сбои операций", callback_data="adm:failures:7")
    kb.button(text="◀️ Главное меню админки", callback_data="adm:main")
    return kb.as_markup()


async def _adm_error_reports(
    callback: CallbackQuery, pool: asyncpg.Pool, page: int, status: str
) -> None:
    """Показать список отчётов об ошибках."""
    offset = page * _PAGE_SIZE
    try:
        reports = await db.get_error_reports(
            pool, status=status, limit=_PAGE_SIZE, offset=offset
        )
        # Общий счётчик для пагинации
        if status == "all":
            total = await pool.fetchval("SELECT COUNT(*) FROM error_reports") or 0
        else:
            total = (
                await pool.fetchval(
                    "SELECT COUNT(*) FROM error_reports WHERE status=$1", status
                )
                or 0
            )
    except Exception as e:
        log_exc_swallow(log, "Ошибка загрузки error_reports")
        await callback.message.edit_text(
            f"❌ Не удалось загрузить отчёты: <code>{owner_error(e)}</code>",
            parse_mode="HTML",
            reply_markup=_back_kb(),
        )
        return

    status_label = _ERR_STATUS_LABELS.get(status, status)
    lines = [
        f"🐛 <b>Отчёты об ошибках — {status_label}</b>",
        f"Всего: <b>{total}</b> · Страница {page + 1}",
        "",
    ]
    if not reports:
        lines.append("Нет отчётов с таким статусом.")

    await callback.message.edit_text(
        "\n".join(lines),
        parse_mode="HTML",
        reply_markup=_error_reports_kb(reports, page, status, total),
    )


def _failures_text(digest: dict) -> str:
    """Текст сводки сбоев операций для админки (см. services.error_digest)."""
    from html import escape
    from services import operation_bus

    days, failed, finished = digest["days"], digest["failed"], digest["finished"]
    lines = [f"📊 <b>Частые сбои операций за {days} дн.</b>"]
    if not failed:
        lines.append("")
        lines.append("За этот срок ни одна операция не сорвалась.")
        return "\n".join(lines)
    share = f" ({failed * 100 / finished:.1f}%)" if finished else ""
    lines.append(
        f"Сорвалось <b>{failed}</b> из {finished} завершённых{share}, "
        f"задето пользователей: <b>{digest['users_hit']}</b>.")
    lines.append("Сверху то, что задело больше людей.")
    for i, g in enumerate(digest["groups"], 1):
        lines.append("")
        lines.append(
            f"{i}. <b>{escape(operation_bus.describe(g['op_type']))}</b>\n"
            f"   людей: {g['users']}, сбоев: {g['count']}, "
            f"пример: операция №{g['example_id']}\n"
            f"   <code>{escape(g['error'])}</code>")
    text = "\n".join(lines)
    return text if len(text) <= 3900 else text[:3900].rsplit("\n\n", 1)[0] + "\n\n…"


async def _adm_failures(callback: CallbackQuery, pool: asyncpg.Pool, days: int) -> None:
    """Сводка: какие операции срываются чаще всего и у скольких людей."""
    from services import error_digest

    kb = InlineKeyboardBuilder()
    for d in (1, 7, 30):
        kb.button(text=("▶ " if d == days else "") + f"{d} дн.",
                  callback_data=f"adm:failures:{d}")
    kb.button(text="🐛 Отчёты пользователей", callback_data="adm:error_reports")
    kb.button(text="◀️ Главное меню админки", callback_data="adm:main")
    kb.adjust(3, 1, 1)
    try:
        text = _failures_text(await error_digest.top_failures(pool, days=days, limit=12))
    except Exception:
        log_exc_swallow(log, "сводка сбоев операций")
        text = "❌ Не удалось собрать сводку сбоев. Попробуйте ещё раз."
    await callback.message.edit_text(text, parse_mode="HTML", reply_markup=kb.as_markup())


async def _adm_show_error_report(
    callback: CallbackQuery, pool: asyncpg.Pool, report_id: int
) -> None:
    """Показать детальный вид одного отчёта об ошибке."""
    _back_kb_err = InlineKeyboardBuilder()
    _back_kb_err.button(
        text="◀️ К списку отчётов", callback_data="adm:error_reports:0:new"
    )

    try:
        report = await db.get_error_report(pool, report_id)
    except Exception as e:
        log_exc_swallow(log, f"Ошибка загрузки отчёта #{report_id}")
        await callback.message.edit_text(
            f"❌ Ошибка загрузки отчёта #{report_id}: {owner_error(e)}",
            parse_mode="HTML",
            reply_markup=_back_kb_err.as_markup(),
        )
        return

    if not report:
        await callback.message.edit_text(
            "❌ Отчёт не найден.",
            parse_mode="HTML",
            reply_markup=_back_kb_err.as_markup(),
        )
        return

    dt = (
        report["created_at"].strftime("%d.%m.%Y %H:%M")
        if report.get("created_at")
        else "?"
    )
    user_label = _html.escape(
        f"@{report['username']}" if report.get("username") else f"id{report['user_id']}"
    )
    status_label = _ERR_STATUS_LABELS.get(report["status"], report["status"])
    notes_val = _html.escape(report["notes"]) if report.get("notes") else ""
    notes_block = f"\n📝 <b>Заметки:</b> {notes_val}" if notes_val else ""
    description_escaped = _html.escape(report["description"] or "")

    text = (
        f"🐛 <b>Отчёт #{report['id']}</b>\n\n"
        f"👤 Пользователь: {user_label} (<code>{report['user_id']}</code>)\n"
        f"📅 Дата: {dt}\n"
        f"🔖 Статус: {status_label}\n"
        f"{notes_block}\n\n"
        f"📋 <b>Описание:</b>\n{description_escaped}"
    )

    kb = InlineKeyboardBuilder()
    # Кнопки смены статуса
    for st, label in _ERR_STATUS_LABELS.items():
        if st != report["status"]:
            kb.button(
                text=f"→ {label}", callback_data=f"adm:err_status:{report_id}:{st}"
            )
    kb.adjust(2)
    kb.button(text="◀️ К списку отчётов", callback_data="adm:error_reports:0:new")
    kb.button(text="◀️ Главное меню", callback_data="adm:main")
    kb.adjust(1)

    # Если есть скриншот — отправляем фото отдельно, затем редактируем сообщение
    if report.get("screenshot_id"):
        try:
            await callback.message.answer_photo(
                photo=report["screenshot_id"],
                caption=f"📸 Скриншот к отчёту #{report['id']}",
            )
        except Exception:
            log_exc_swallow(
                log, f"Не удалось отправить скриншот для отчёта #{report_id}"
            )
        text += "\n\n📸 Скриншот отправлен выше."

    await callback.message.edit_text(
        text, parse_mode="HTML", reply_markup=kb.as_markup()
    )


async def _adm_set_error_report_status(
    callback: CallbackQuery, pool: asyncpg.Pool, report_id: int, new_status: str
) -> None:
    """Изменить статус отчёта об ошибке."""
    _back_kb_err = InlineKeyboardBuilder()
    _back_kb_err.button(
        text="◀️ К списку отчётов", callback_data="adm:error_reports:0:new"
    )

    try:
        ok = await db.update_error_report_status(pool, report_id, new_status)
    except Exception as e:
        log_exc_swallow(log, f"Ошибка обновления статуса отчёта #{report_id}")
        await callback.message.edit_text(
            f"❌ Ошибка при обновлении статуса: {owner_error(e)}",
            parse_mode="HTML",
            reply_markup=_back_kb_err.as_markup(),
        )
        return

    if not ok:
        await callback.message.edit_text(
            "❌ Отчёт не найден.",
            parse_mode="HTML",
            reply_markup=_back_kb_err.as_markup(),
        )
        return

    # Перезагрузить детальный вид — новый статус сразу виден
    await _adm_show_error_report(callback, pool, report_id)


# ── New user tracker (called from start.py or inline) ─────────────────────────


async def notify_new_platform_user(
    bot, pool: asyncpg.Pool, user_id: int, username: str | None, first_name: str
) -> None:
    """Карточка подтверждённой регистрации в личку постоянным администраторам.

    Только данные Telegram, полученные при регистрации; без запросов к CRM,
    телефонам и сессиям. Временный вход в админку не подписывает на карточки.
    """
    if not _NOTIFY_NEW_USERS:
        return
    if isinstance(user_id, bool) or not isinstance(user_id, int) or not 0 < user_id < 2**52:
        return

    recipients: set[int] = set()
    for raw in os.getenv("ADMIN_IDS", "").split(","):
        value = raw.strip()
        if not (1 <= len(value) <= 16 and value.isascii() and value.isdecimal()):
            continue
        admin_id = int(value)
        if 0 < admin_id < 2**52:
            recipients.add(admin_id)

    if not recipients:
        # Fallback: ADMIN_IDS пуст — берём первого платящего владельца из БД.
        # Сортировка по registered_at (не created_at): у platform_users такой
        # колонки нет, запрос с created_at падал и уведомление терялось.
        try:
            fallback = await pool.fetchval(
                "SELECT user_id FROM platform_users WHERE current_plan IS NOT NULL "
                "ORDER BY registered_at ASC LIMIT 1"
            )
            if fallback:
                recipients = {int(fallback)}
                log.info(
                    "new_platform_user: ADMIN_IDS пуст — fallback на первого пользователя user_id=%s",
                    fallback,
                )
        except Exception:
            log_exc_swallow(log, "new_platform_user: fallback owner query failed")
    if not recipients:
        log.debug("new_platform_user: no permanent admin recipients configured")
        return

    from bot.handlers.admin_users import AdminUserCb
    from services.security import validate_username

    name = " ".join(first_name.split())[:128] if isinstance(first_name, str) else ""
    handle = username.strip().lstrip("@") if isinstance(username, str) else ""
    handle = handle if validate_username(handle) else ""
    text = (
        "🆕 <b>Новая регистрация в Infragram</b>\n\n"
        f"👤 Имя: <b>{_html.escape(name or 'Без имени')}</b>\n"
        f"Имя пользователя: {'@' + handle if handle else 'не указано'}\n"
        f"ID Telegram: <code>{user_id}</code>"
    )
    kb = InlineKeyboardBuilder()
    kb.button(text="👤 Карточка пользователя",
              callback_data=AdminUserCb(action="user_actions", user_id=user_id))
    kb.button(text="💬 Профиль Telegram",
              url=f"https://t.me/{handle}" if handle else f"tg://user?id={user_id}")
    kb.adjust(1)
    markup = kb.as_markup()

    failures = 0
    for admin_id in sorted(recipients):
        try:
            await bot.send_message(admin_id, text, parse_mode="HTML", reply_markup=markup,
                                   disable_web_page_preview=True)
        except Exception:
            # Telegram exceptions may contain request contents and chat IDs.
            failures += 1
    if failures:
        log.warning("new_platform_user: alert failed for %d recipient(s)", failures)


# ── Activity Logs Admin Screen ────────────────────────────────────────────────

_LOG_PAGE_SIZE = 25

_EVENT_ICONS = {
    "command": "⌨️",
    "callback": "🖱",
    "message": "💬",
    "error": "❌",
}


def _logs_kb(
    source: str, sf: str | None, page: int, has_next: bool
) -> InlineKeyboardBuilder:
    sf_str = sf or "none"
    kb = InlineKeyboardBuilder()
    # Filter tabs
    if source == "ui":
        kb.button(text="🖱 UI (сейчас)", callback_data="adm:logs")
        kb.button(text="⚙️ TG-операции", callback_data="adm:logs_ops")
    else:
        kb.button(text="🖱 UI", callback_data="adm:logs")
        kb.button(text="⚙️ TG-операции (сейчас)", callback_data="adm:logs_ops")
    # Error filter
    err_cb = "adm:logs_err" if source == "ui" else "adm:logs_ops_err"
    if sf == "error":
        kb.button(
            text="🔴 Только ошибки (сейчас)",
            callback_data=f"adm:logs_p:{source}:none:0",
        )
    else:
        kb.button(text="🔴 Только ошибки", callback_data=err_cb)
    kb.button(text="🔍 По пользователю", callback_data="adm:logs_find_user")
    # Pagination
    if page > 0:
        kb.button(
            text="◀️ Назад", callback_data=f"adm:logs_p:{source}:{sf_str}:{page - 1}"
        )
    if has_next:
        kb.button(
            text="▶️ Далее", callback_data=f"adm:logs_p:{source}:{sf_str}:{page + 1}"
        )
    kb.button(text="🔄 Обновить", callback_data=f"adm:logs_p:{source}:{sf_str}:{page}")
    kb.button(text="📥 Скачать CSV", callback_data=f"adm:logs_csv:{source}:{sf_str}")
    kb.button(text="◀️ Операции", callback_data="adm:section_ops")
    nav_cols = (
        1 if (page == 0 and not has_next) else (2 if (page > 0 and has_next) else 1)
    )
    kb.adjust(2, 1, 1, nav_cols, 2, 1)
    return kb


async def _adm_logs(
    callback: CallbackQuery,
    pool: asyncpg.Pool,
    source: str = "ui",
    status_filter: str | None = None,
    page: int = 0,
    owner_filter: int | None = None,
) -> None:
    offset = page * _LOG_PAGE_SIZE
    lines = []
    has_next = False

    if source == "ui":
        try:
            rows = await db.get_activity_feed(
                pool,
                owner_id=owner_filter,
                status_filter=status_filter,
                limit=_LOG_PAGE_SIZE + 1,
                offset=offset,
            )
        except Exception as e:
            log.warning('handler error in _adm_logs: %s', e)
            rows = []
        has_next = len(rows) > _LOG_PAGE_SIZE
        rows = rows[:_LOG_PAGE_SIZE]

        title_parts = ["📊 <b>Логи действий (UI)</b>"]
        if owner_filter:
            title_parts.append(f" · uid:<code>{owner_filter}</code>")
        if status_filter == "error":
            title_parts.append(" · 🔴 ошибки")
        title_parts.append(f" · стр.{page + 1}")
        lines.append("".join(title_parts))
        lines.append("")

        if not rows:
            lines.append("Нет записей.")
        else:
            for r in rows:
                dt = (
                    r["occurred_at"].strftime("%d.%m %H:%M")
                    if r.get("occurred_at")
                    else "?"
                )
                uid = r.get("owner_id") or "?"
                etype = r.get("event_type") or "?"
                icon = _EVENT_ICONS.get(etype, "•")
                action = _html.escape((r.get("action") or "")[:45])
                detail = r.get("detail") or ""
                detail_str = f" <i>{_html.escape(detail[:30])}</i>" if detail else ""
                status = r.get("status") or "ok"
                dur = r.get("duration_ms")
                dur_str = f" {dur}ms" if dur is not None else ""
                if status == "error":
                    err = r.get("error_msg") or ""
                    lines.append(
                        f"<code>{dt}</code> {icon} uid:{uid} <b>{action}</b>{detail_str} ❌{dur_str}"
                    )
                    if err:
                        lines.append(f"  └ <code>{_html.escape(err[:80])}</code>")
                elif status == "warning":
                    err = r.get("error_msg") or ""
                    lines.append(
                        f"<code>{dt}</code> {icon} uid:{uid} {action}{detail_str} ⚠️{dur_str}"
                    )
                    if err:
                        lines.append(f"  └ <code>{_html.escape(err[:80])}</code>")
                else:
                    lines.append(
                        f"<code>{dt}</code> {icon} uid:{uid} {action}{detail_str} ✅{dur_str}"
                    )

        # Activity stats header
        try:
            stats = await db.get_activity_stats(pool)
            lines.insert(
                1,
                f"⚡ За час: {stats['last_hour']} событий · "
                f"👥 {stats['active_users_hour']} активных · "
                f"🔴 Ошибок/24ч: {stats['errors_day']}",
            )
        except Exception as e:
            log.warning('handler error in _adm_logs: %s', e)

    else:  # ops
        try:
            rows = await db.get_account_ops_feed(
                pool,
                owner_id=owner_filter,
                status_filter=status_filter,
                limit=_LOG_PAGE_SIZE + 1,
                offset=offset,
            )
        except Exception as e:
            log.warning('handler error in _adm_logs: %s', e)
            rows = []
        has_next = len(rows) > _LOG_PAGE_SIZE
        rows = rows[:_LOG_PAGE_SIZE]

        title_parts = ["⚙️ <b>Логи TG-операций</b>"]
        if owner_filter:
            title_parts.append(f" · uid:<code>{owner_filter}</code>")
        if status_filter == "error":
            title_parts.append(" · 🔴 ошибки")
        title_parts.append(f" · стр.{page + 1}")
        lines.append("".join(title_parts))
        lines.append("")

        if not rows:
            lines.append("Нет записей.")
        else:
            for r in rows:
                dt = (
                    r["occurred_at"].strftime("%d.%m %H:%M")
                    if r.get("occurred_at")
                    else "?"
                )
                uid = r.get("owner_id") or "?"
                action = _html.escape((r.get("action") or "")[:30])
                target = r.get("target") or ""
                target_str = (
                    f" → <code>{_html.escape(target[:25])}</code>" if target else ""
                )
                result = r.get("result") or "?"
                dur = r.get("duration_ms")
                dur_str = f" {dur}ms" if dur is not None else ""
                flood = r.get("flood_wait_s")
                flood_str = f" ⏳{flood}s" if flood else ""
                if result == "success":
                    lines.append(
                        f"<code>{dt}</code> ⚙️ uid:{uid} {action}{target_str} ✅{dur_str}"
                    )
                elif result == "partial":
                    err = r.get("error_msg") or ""
                    lines.append(
                        f"<code>{dt}</code> ⚙️ uid:{uid} {action}{target_str} ⚡{dur_str}"
                    )
                    if err:
                        lines.append(f"  └ <code>{_html.escape(err[:70])}</code>")
                elif result == "flood_wait":
                    lines.append(
                        f"<code>{dt}</code> ⚙️ uid:{uid} {action}{target_str} ⚠️{flood_str}"
                    )
                else:
                    err = r.get("error_msg") or ""
                    lines.append(
                        f"<code>{dt}</code> ⚙️ uid:{uid} {action}{target_str} ❌{dur_str}"
                    )
                    if err:
                        lines.append(f"  └ <code>{_html.escape(err[:70])}</code>")

    text = "\n".join(lines)
    # Telegram message limit guard
    if len(text) > 3800:
        text = text[:3800] + "\n\n<i>...обрезано</i>"

    kb = _logs_kb(source, status_filter, page, has_next)
    try:
        await callback.message.edit_text(
            text, parse_mode="HTML", reply_markup=kb.as_markup()
        )
    except Exception as _e:
        log.warning('handler error in _adm_logs: %s', _e)
        _e_str = str(_e).lower()
        if "not modified" not in _e_str:
            try:
                await callback.message.answer(
                    text, parse_mode="HTML", reply_markup=kb.as_markup()
                )
            except Exception as e:
                log.warning('handler error in _adm_logs: %s', e)


# ── Subscription Gate Management ──────────────────────────────────────────────


def _gate_kb(channels: list, gate_on: bool):
    kb = InlineKeyboardBuilder()
    toggle_text = "🔴 Выключить гейт" if gate_on else "🟢 Включить гейт"
    kb.button(text=toggle_text, callback_data="adm:gate_toggle")
    kb.button(text="➕ Добавить канал", callback_data="adm:gate_add_ask")
    if gate_on and channels:
        kb.button(text="📢 Оповестить всех незарегистрированных", callback_data="adm:gate_notify_all")
    _shown = _cap(channels)
    for ch in _shown:
        safe = _html.escape(ch["channel_title"] or ch["channel_username"])
        kb.button(
            text=f"🗑 {safe}", callback_data=f"adm:gate_del:{ch['id']}"
        )
    _cap_note(kb, channels, _shown, what="ch")
    kb.button(text="🏠 Админка", callback_data="adm:main")
    kb.adjust(1)
    return kb.as_markup()


def _gate_text(gate_on: bool, channels: list) -> str:
    status = "🟢 <b>ВКЛЮЧЁН</b>" if gate_on else "🔴 <b>ВЫКЛЮЧЕН</b>"
    if channels:
        ch_lines = "\n".join(
            f"  • {_html.escape(ch['channel_title'] or ch['channel_username'])} "
            f"(<code>{_html.escape(ch['channel_username'])}</code>)"
            for ch in channels
        )
    else:
        ch_lines = "  <i>каналов нет</i>"
    return (
        f"🔒 <b>Подписка-гейт</b>\n\n"
        f"Статус: {status}\n\n"
        f"Каналы для обязательной подписки:\n{ch_lines}\n\n"
        "Нажмите «🗑 название» чтобы удалить канал.\n"
        "Бот должен быть участником каналов чтобы проверять подписку."
    )


# ── AI-ключи провайдеров (настройка из UI вместо env) ────────────────────────
_AI_PROVIDERS = [
    ("openai", "OpenAI (ChatGPT)", "ai_openai_key", "OPENAI_API_KEY"),
    ("anthropic", "Anthropic (Claude)", "ai_anthropic_key", "ANTHROPIC_API_KEY"),
    ("openrouter", "OpenRouter", "ai_openrouter_key", "OPENROUTER_API_KEY"),
    ("groq", "Groq", "ai_groq_key", "GROQ_API_KEY"),
    ("gemini", "Google Gemini", "ai_gemini_key", "GEMINI_API_KEY"),
]


async def _ai_keys_menu(callback: CallbackQuery, pool: asyncpg.Pool) -> None:
    from services.ai_providers import configured_providers
    active = {p.name for p in configured_providers()}
    # Anthropic (Claude) — отдельный путь (ai_claude), не входит в OpenAI-совместимые
    # configured_providers(): считаем его настроенным по наличию ключа/ambient.
    try:
        from services import ai_claude
        if ai_claude.enabled():
            active.add("anthropic")
    except Exception:
        pass
    kb = InlineKeyboardBuilder()
    lines = [
        "🤖 <b>AI-ключи провайдеров</b>\n",
        "Нужны для: нарратива, агента роста, AI-ассистент, SEO-AI, "
        "AI-генерация шаблонов/постов и ОСМЫСЛЕННЫЙ разогрев чатов (Claude).\n",
    ]
    for pid, plabel, skey, _env in _AI_PROVIDERS:
        is_on = pid in active
        lines.append(f"{'✅' if is_on else '⚪️'} <b>{plabel}</b> — {'настроен' if is_on else 'не задан'}")
        kb.button(
            text=f"{'🔄 Изменить' if is_on else '➕ Задать'} {plabel}",
            callback_data=f"adm:ai_set:{pid}",
        )
    for pid, plabel, skey, _env in _AI_PROVIDERS:
        if pid in active:
            kb.button(text=f"🗑 Удалить {plabel}", callback_data=f"adm:ai_del:{pid}")
    # Тумблер «Claude без ключа» (ambient): SDK сам резолвит креды окружения
    # (OAuth-профиль/WIF/дефолт). Работает, только если такие креды есть в
    # окружении деплоя; иначе нужен обычный ключ Anthropic.
    amb_on = bool(await db.get_platform_setting(pool, "ai_anthropic_ambient", ""))
    lines.append(f"\n{'🆓✅' if amb_on else '🆓⚪️'} <b>Claude без ключа (ambient)</b> — "
                 f"{'включён' if amb_on else 'выключен'}")
    kb.button(text=f"{'🔴 Выключить' if amb_on else '🆓 Включить'} Claude без ключа",
              callback_data="adm:ai_ambient")
    kb.button(text="◀️ Назад", callback_data="adm:main")
    kb.adjust(1)
    lines.append(
        "\n<i>Ключи хранятся в БД в зашифрованном виде и имеют приоритет над "
        "переменными окружения.</i>"
    )
    await callback.message.edit_text(
        "\n".join(lines), parse_mode="HTML", reply_markup=kb.as_markup()
    )


@router.callback_query(F.data == "adm:ai_keys")
async def cb_adm_ai_keys(callback: CallbackQuery, pool: asyncpg.Pool) -> None:
    if not _is_admin(callback.from_user.id):
        await callback.answer("⛔ Только для администраторов платформы.", show_alert=True)
        return
    await safe_answer(callback)
    await _ai_keys_menu(callback, pool)


@router.callback_query(F.data == "adm:ai_ambient")
async def cb_adm_ai_ambient(callback: CallbackQuery, pool: asyncpg.Pool) -> None:
    """Тумблер «Claude без ключа» (ambient): keyless-резолв кредов SDK."""
    if not _is_admin(callback.from_user.id):
        await callback.answer("⛔ Только для администраторов платформы.", show_alert=True)
        return
    await safe_answer(callback)
    cur = bool(await db.get_platform_setting(pool, "ai_anthropic_ambient", ""))
    new = "" if cur else "1"
    await db.set_platform_setting(pool, "ai_anthropic_ambient", new)
    from services.ai_providers import set_ai_keys
    set_ai_keys({"ANTHROPIC_USE_AMBIENT": new})   # "" снимает override
    await _ai_keys_menu(callback, pool)


# ── Дневной бюджет действий на аккаунт (долговечность) ───────────────────────
@router.callback_query(F.data == "adm:budget")
async def cb_adm_budget(callback: CallbackQuery, pool: asyncpg.Pool) -> None:
    if not _is_admin(callback.from_user.id):
        await callback.answer("⛔ Только для администраторов платформы.", show_alert=True)
        return
    await safe_answer(callback)
    from services.account_budget import get_daily_budget, DEFAULT_DAILY_BUDGET
    cur = await get_daily_budget(pool)
    kb = InlineKeyboardBuilder()
    for n in (25, 50, 75, 100, 150):
        mark = "✅ " if n == cur else ""
        kb.button(text=f"{mark}{n}/сутки", callback_data=f"adm:budget_set:{n}")
    kb.button(text=("✅ Без лимита" if cur <= 0 else "♾ Без лимита"), callback_data="adm:budget_set:0")
    kb.button(text="◀️ Назад", callback_data="adm:main")
    kb.adjust(2, 2, 1, 1, 1)
    await callback.message.edit_text(
        "📊 <b>Дневной лимит действий на аккаунт</b>\n\n"
        f"Текущий: <b>{'без лимита' if cur <= 0 else str(cur) + '/сутки'}</b>\n"
        f"По умолчанию: {DEFAULT_DAILY_BUDGET}\n\n"
        "Аккаунты, исчерпавшие лимит за 24ч, исключаются из массовых операций "
        "(публикация/вступление/выход) — это продлевает жизнь аккаунтов.\n"
        "<i>Меньше действий = меньше риск спам-фильтра Telegram.</i>",
        parse_mode="HTML",
        reply_markup=kb.as_markup(),
    )


@router.callback_query(F.data.startswith("adm:budget_set:"))
async def cb_adm_budget_set(callback: CallbackQuery, pool: asyncpg.Pool) -> None:
    if not _is_admin(callback.from_user.id):
        await callback.answer("⛔ Только для администраторов платформы.", show_alert=True)
        return
    try:
        n = int(callback.data.removeprefix("adm:budget_set:"))
    except (TypeError, ValueError):
        await callback.answer("⚠️ Кнопка устарела. Откройте раздел заново.", show_alert=True)
        return
    try:
        await db.set_platform_setting(pool, "account_daily_action_budget", str(n))
    except Exception:
        log_exc_swallow(log, "adm budget_set")
    await callback.answer(
        "Лимит снят" if n <= 0 else f"Лимит: {n}/сутки", show_alert=True
    )
    await cb_adm_budget(callback, pool)


@router.callback_query(F.data.startswith("adm:ai_set:"))
async def cb_adm_ai_set(callback: CallbackQuery, state: FSMContext) -> None:
    if not _is_admin(callback.from_user.id):
        await callback.answer("⛔ Только для администраторов платформы.", show_alert=True)
        return
    pid = callback.data.removeprefix("adm:ai_set:")
    meta = next((p for p in _AI_PROVIDERS if p[0] == pid), None)
    if not meta:
        await callback.answer("⚠️ Кнопка устарела. Откройте раздел заново.", show_alert=True)
        return
    await safe_answer(callback)
    await state.set_state(AiKeyFSM.waiting_key)
    await state.update_data(ai_provider=pid)
    kb = InlineKeyboardBuilder()
    kb.button(text="❌ Отмена", callback_data="adm:ai_keys")
    await callback.message.edit_text(
        f"🔑 <b>Ключ {meta[1]}</b>\n\n"
        f"Отправьте API-ключ одним сообщением.\n"
        f"<i>Сообщение с ключом будет сразу удалено из чата в целях безопасности.</i>",
        parse_mode="HTML",
        reply_markup=kb.as_markup(),
    )


@router.callback_query(F.data.startswith("adm:ai_del:"))
async def cb_adm_ai_del(callback: CallbackQuery, pool: asyncpg.Pool) -> None:
    if not _is_admin(callback.from_user.id):
        await callback.answer("⛔ Только для администраторов платформы.", show_alert=True)
        return
    pid = callback.data.removeprefix("adm:ai_del:")
    meta = next((p for p in _AI_PROVIDERS if p[0] == pid), None)
    if not meta:
        await callback.answer("⚠️ Кнопка устарела. Откройте раздел заново.", show_alert=True)
        return
    try:
        await db.set_platform_setting(pool, meta[2], "")
        from services.ai_providers import set_ai_keys
        set_ai_keys({meta[3]: ""})
    except Exception:
        log_exc_swallow(log, "adm ai_del")
    await callback.answer(f"{meta[1]} удалён", show_alert=True)
    await _ai_keys_menu(callback, pool)


@router.message(AiKeyFSM.waiting_key)
async def msg_ai_key(message: Message, state: FSMContext, pool: asyncpg.Pool) -> None:
    if not _is_admin(message.from_user.id):
        await state.clear()
        return
    data = await state.get_data()
    pid = data.get("ai_provider", "")
    meta = next((p for p in _AI_PROVIDERS if p[0] == pid), None)
    key = (message.text or "").strip()
    # Удаляем сообщение с секретом из чата
    try:
        await message.delete()
    except Exception:
        log_exc_swallow(log, "msg_ai_key: delete secret msg")
    await state.clear()
    if not meta or not key:
        await message.answer("⚠️ Ключ не задан.", reply_markup=_back_kb().as_markup())
        return
    try:
        from services.token_vault import encrypt_token
        from services.ai_providers import set_ai_keys, configured_providers
        await db.set_platform_setting(pool, meta[2], encrypt_token(key))
        set_ai_keys({meta[3]: key})
        n = len(configured_providers())
    except Exception as exc:
        log.warning("msg_ai_key save failed: %s", exc)
        await message.answer(
            "⚠️ Не удалось сохранить ключ.", reply_markup=_back_kb().as_markup()
        )
        return
    kb = InlineKeyboardBuilder()
    kb.button(text="🤖 AI-ключи", callback_data="adm:ai_keys")
    kb.button(text="◀️ Админка", callback_data="adm:main")
    kb.adjust(1)
    await message.answer(
        f"✅ Ключ <b>{meta[1]}</b> сохранён (зашифрован).\n"
        f"Активных AI-провайдеров: <b>{n}</b>.",
        parse_mode="HTML",
        reply_markup=kb.as_markup(),
    )


@router.callback_query(F.data == "adm:gate")
async def cb_adm_gate(callback: CallbackQuery, pool: asyncpg.Pool) -> None:
    if not _is_admin(callback.from_user.id):
        await callback.answer("⛔ Только для администраторов платформы.", show_alert=True)
        return
    await safe_answer(callback)
    channels = await db.get_subscription_gate_channels(pool)
    gate_on = get_gate_enabled()
    await callback.message.edit_text(
        _gate_text(gate_on, channels),
        parse_mode="HTML",
        reply_markup=_gate_kb(channels, gate_on),
    )


@router.callback_query(F.data == "adm:gate_toggle")
async def cb_adm_gate_toggle(callback: CallbackQuery, pool: asyncpg.Pool) -> None:
    if not _is_admin(callback.from_user.id):
        await callback.answer("⛔ Только для администраторов платформы.", show_alert=True)
        return
    new_val = not get_gate_enabled()
    set_gate_enabled(new_val)
    await db.set_platform_setting(pool, "gate_enabled", "true" if new_val else "false")
    # Reload channels into memory
    channels = await db.get_subscription_gate_channels(pool)
    set_gate_channels(channels)
    label = "включён ✅" if new_val else "выключен ❌"
    await callback.answer(f"Гейт {label}")
    await callback.message.edit_text(
        _gate_text(new_val, channels),
        parse_mode="HTML",
        reply_markup=_gate_kb(channels, new_val),
    )


@router.callback_query(F.data == "adm:gate_add_ask")
async def cb_adm_gate_add_ask(callback: CallbackQuery, state: FSMContext) -> None:
    if not _is_admin(callback.from_user.id):
        await callback.answer("⛔ Только для администраторов платформы.", show_alert=True)
        return
    await safe_answer(callback)
    await state.set_state(GateAddFSM.waiting_username)
    kb = InlineKeyboardBuilder()
    kb.button(text="❌ Отмена", callback_data="adm:gate")
    kb.adjust(1)
    await callback.message.edit_text(
        "🔒 <b>Добавить канал в гейт</b>\n\n"
        "Введите @username канала или ссылку:\n"
        "<code>@mychannel</code> или <code>https://t.me/mychannel</code>\n\n"
        "⚠️ Бот должен быть участником (подписчиком) канала "
        "чтобы проверять подписку пользователей.",
        parse_mode="HTML",
        reply_markup=kb.as_markup(),
    )


@router.message(GateAddFSM.waiting_username)
async def msg_gate_add(message: Message, state: FSMContext, pool: asyncpg.Pool) -> None:
    if not _is_admin(message.from_user.id):
        await state.clear()
        return
    raw = (message.text or "").strip()
    # Normalise to @username
    if raw.startswith("https://t.me/"):
        username = "@" + raw.split("https://t.me/")[-1].split("/")[0].lstrip("@")
    elif raw.startswith("t.me/"):
        username = "@" + raw.split("t.me/")[-1].split("/")[0].lstrip("@")
    elif raw.startswith("@"):
        username = raw.split()[0]
    else:
        username = "@" + raw.split()[0].lstrip("@")

    if len(username) < 3 or not username[1:].replace("_", "").isalnum():
        await message.answer(
            "❌ Некорректный @username. Введите ещё раз или нажмите Отмена:",
            reply_markup=InlineKeyboardBuilder()
            .button(text="❌ Отмена", callback_data="adm:gate")
            .as_markup(),
        )
        return

    # Резолвим канал ДО записи: получаем актуальное название и проверяем, что
    # бот — участник. Если бот не в канале, проверка подписки провалится
    # (fail-closed) и гейт заблокирует ВСЕХ пользователей — предупреждаем.
    resolved_title = ""
    bot_in_channel = False
    resolve_warning = ""
    try:
        _bot = message.bot
        _chat = await _bot.get_chat(username)
        resolved_title = _chat.title or ""
        try:
            _me = await _bot.get_me()
            _mem = await _bot.get_chat_member(username, _me.id)
            bot_in_channel = _mem.status in ("member", "administrator", "creator")
        except Exception as e:
            log.warning('handler error in msg_gate_add: %s', e)
            bot_in_channel = False
        if not bot_in_channel:
            resolve_warning = (
                "\n\n⚠️ <b>Бот не найден среди участников канала.</b>\n"
                "Добавьте бота в канал (лучше администратором), иначе гейт "
                "не сможет проверять подписку и заблокирует всех пользователей."
            )
    except Exception as e:
        log.warning('handler error in msg_gate_add: %s', e)
        resolve_warning = (
            "\n\n⚠️ <b>Не удалось открыть канал.</b>\n"
            f"Проверьте, что <code>{_html.escape(username)}</code> существует и "
            "бот добавлен в него. Иначе проверка подписки будет падать."
        )

    try:
        await db.add_subscription_gate_channel(pool, username, title=resolved_title)
    except Exception as exc:
        log.warning('handler error in msg_gate_add: %s', exc)
        await state.clear()
        await message.answer(f"❌ Ошибка БД: {owner_error(exc)}", parse_mode="HTML", reply_markup=terminal_kb())
        return

    # Reload channels into memory
    channels = await db.get_subscription_gate_channels(pool)
    set_gate_channels(channels)
    await state.clear()
    gate_on = get_gate_enabled()
    _name = _html.escape(resolved_title) + " " if resolved_title else ""
    await message.answer(
        f"✅ Канал {_name}<code>{_html.escape(username)}</code> добавлен."
        f"{resolve_warning}\n\n"
        + _gate_text(gate_on, channels),
        parse_mode="HTML",
        reply_markup=_gate_kb(channels, gate_on),
    )


@router.callback_query(F.data.startswith("adm:gate_del:"))
async def cb_adm_gate_del(callback: CallbackQuery, pool: asyncpg.Pool) -> None:
    if not _is_admin(callback.from_user.id):
        await callback.answer("⛔ Только для администраторов платформы.", show_alert=True)
        return
    try:
        channel_id = int(callback.data.split(":")[-1])
    except ValueError:
        await callback.answer("⚠️ Кнопка устарела. Откройте раздел заново.", show_alert=True)
        return
    await safe_answer(callback)
    await db.remove_subscription_gate_channel(pool, channel_id)
    channels = await db.get_subscription_gate_channels(pool)
    set_gate_channels(channels)
    gate_on = get_gate_enabled()
    await callback.message.edit_text(
        _gate_text(gate_on, channels),
        parse_mode="HTML",
        reply_markup=_gate_kb(channels, gate_on),
    )


async def _gate_notify_all_task(
    bot,
    pool: asyncpg.Pool,
    admin_id: int,
    user_ids: list[int],
    channels: list[dict],
) -> None:
    """Background: check & notify every platform user who isn't subscribed."""
    text = build_gate_text(channels)
    markup = build_gate_markup(channels)
    sent = skipped = errors = 0

    for uid in user_ids:
        try:
            missing = await gate_check_membership(bot, uid, channels)
            if not missing:
                skipped += 1
                await asyncio.sleep(0.1)  # небольшая пауза между API-проверками
            else:
                await bot.send_message(uid, text, reply_markup=markup, parse_mode="HTML")
                sent += 1
                await asyncio.sleep(1.0)  # 1 сообщение/сек — безопасный темп
        except Exception as e:
            log.warning('handler error in _gate_notify_all_task: %s', e)
            errors += 1
            await asyncio.sleep(0.1)

    try:
        await bot.send_message(
            admin_id,
            f"✅ <b>Рассылка гейта завершена</b>\n\n"
            f"📢 Уведомлено: <b>{sent}</b>\n"
            f"✅ Уже подписаны: <b>{skipped}</b>\n"
            f"⚠️ Ошибок (бот заблокирован и т.п.): <b>{errors}</b>\n"
            f"Всего обработано: <b>{sent + skipped + errors}</b>",
            parse_mode="HTML",
        )
    except Exception as e:
        log.warning('handler error in _gate_notify_all_task: %s', e)


@router.callback_query(F.data == "adm:gate_notify_all")
async def cb_adm_gate_notify_all(
    callback: CallbackQuery, pool: asyncpg.Pool
) -> None:
    if not _is_admin(callback.from_user.id):
        await callback.answer("⛔ Только для администраторов платформы.", show_alert=True)
        return

    channels = get_gate_channels()
    if not get_gate_enabled() or not channels:
        await callback.answer("Гейт не включён или нет каналов!", show_alert=True)
        return

    await callback.answer("⏳ Запускаю…")

    rows = await pool.fetch(
        "SELECT user_id FROM platform_users WHERE NOT COALESCE(is_banned, false) ORDER BY user_id"
    )
    user_ids = [r["user_id"] for r in rows]
    total = len(user_ids)

    from services.bg_tasks import spawn  # strong-ссылка (класс #14): рассылка не должна умереть от GC
    spawn(
        _gate_notify_all_task(callback.bot, pool, callback.from_user.id, user_ids, channels)
    )

    kb = InlineKeyboardBuilder()
    kb.button(text="◀️ К настройкам гейта", callback_data="adm:gate")
    kb.adjust(1)
    await callback.message.edit_text(
        f"⏳ <b>Рассылка запущена</b>\n\n"
        f"Всего пользователей в очереди: <b>{total}</b>\n"
        f"Проверяю подписку и отправляю уведомления незарегистрированным…\n\n"
        f"<i>Темп: 1 сообщение/сек. Отчёт придёт по завершении.</i>",
        parse_mode="HTML",
        reply_markup=kb.as_markup(),
    )


# ── Infragram Channel Management ─────────────────────────────────────────────


async def _adm_bm_channel(event, pool: asyncpg.Pool) -> None:
    """Показать раздел управления каналом Infragram."""
    from services import botmother_channel as _bmc

    channel_id = await _bmc.get_channel_id(pool)
    ch_label = f"<code>{channel_id}</code>" if channel_id else "❌ не настроен"

    kb = InlineKeyboardBuilder()
    kb.button(text="⚙️ Задать ID канала", callback_data="adm:bm_channel_set_id")
    if channel_id:
        kb.button(text="🚀 Промо: Возможности системы", callback_data="adm:bm_post_feature")
        kb.button(text="📣 Промо: Реклама в Infragram", callback_data="adm:bm_post_adoffer")
        kb.button(text="📝 Пост: Произвольный текст", callback_data="adm:bm_post_update")
    kb.button(text="◀️ Админка", callback_data="adm:main")
    kb.adjust(1)

    text = (
        "📢 <b>Канал Infragram</b>\n\n"
        f"Канал: {ch_label}\n\n"
        "<b>Типы публикаций:</b>\n"
        "🚀 <b>Возможности</b> — показывает конкретную фичу (6 ротирующих вариантов)\n"
        "📣 <b>Реклама</b> — оффер для рекламодателей\n"
        "📝 <b>Произвольный</b> — changelog, обновления, анонсы\n\n"
        "<i>Автоматически: ротирующий промо-пост раз в 3 дня.\n"
        "Бот должен быть администратором канала.</i>"
    )
    msg = event.message if hasattr(event, "message") else event
    try:
        await msg.edit_text(text, parse_mode="HTML", reply_markup=kb.as_markup())
    except Exception as e:
        log.warning('handler error in _adm_bm_channel: %s', e)
        await msg.answer(text, parse_mode="HTML", reply_markup=kb.as_markup())


@router.message(InfragramChannelFSM.set_channel_id)
async def fsm_bm_set_channel_id(message: Message, state: FSMContext, pool: asyncpg.Pool) -> None:
    if not _is_admin(message.from_user.id):
        await state.clear()
        return
    value = (message.text or "").strip()
    if not value:
        await message.answer("⚠️ Введите ID или @username канала.", reply_markup=cancel_kb())
        return
    from services import botmother_channel as _bmc
    await _bmc.set_channel_id(pool, value)
    await state.clear()
    kb = InlineKeyboardBuilder()
    kb.button(text="📢 К настройкам канала", callback_data="adm:bm_channel")
    kb.adjust(1)
    await message.answer(
        f"✅ <b>Канал сохранён:</b> <code>{_html.escape(value)}</code>\n\n"
        f"Теперь бот будет публиковать посты в этот канал.",
        parse_mode="HTML",
        reply_markup=kb.as_markup(),
    )


@router.message(InfragramChannelFSM.write_post)
async def fsm_bm_write_post(message: Message, state: FSMContext, pool: asyncpg.Pool) -> None:
    if not _is_admin(message.from_user.id):
        await state.clear()
        return
    text = (message.text or "").strip()
    if not text:
        await message.answer("⚠️ Текст не может быть пустым.", reply_markup=cancel_kb())
        return
    await state.update_data(post_text=text)
    await state.set_state(InfragramChannelFSM.confirm_post)

    kb = InlineKeyboardBuilder()
    kb.button(text="✅ Опубликовать", callback_data="adm:bm_post_confirm")
    kb.button(text="✏️ Исправить", callback_data="adm:bm_post_update")
    kb.button(text="❌ Отмена", callback_data="adm:bm_channel")
    kb.adjust(1)
    await message.answer(
        f"<b>Предпросмотр поста:</b>\n\n{text}\n\n"  # HTML намеренно: пост пишется разметкой
        f"<i>Опубликовать в канал Infragram?</i>",
        parse_mode="HTML",
        reply_markup=kb.as_markup(),
    )


@router.callback_query(F.data == "adm:bm_post_confirm")
async def cb_bm_post_confirm(callback: CallbackQuery, state: FSMContext, pool: asyncpg.Pool) -> None:
    if not _is_admin(callback.from_user.id):
        await callback.answer("⛔ Только для администраторов платформы.", show_alert=True)
        return
    await safe_answer(callback)
    data = await state.get_data()
    await state.clear()
    text = data.get("post_text", "")
    if not text:
        await callback.answer("❌ Текст поста не найден.", show_alert=True)
        return
    from services import botmother_channel as _bmc
    ok = await _bmc.post(pool, callback.bot, text)
    status = "✅ Пост опубликован!" if ok else "❌ Ошибка публикации (канал не настроен?)"
    await callback.answer(status, show_alert=True)
    await _adm_bm_channel(callback, pool)
