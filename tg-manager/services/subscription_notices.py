"""Напоминания владельцу о сроке подписки.

ЗАЧЕМ. `scheduler.expire_stale_subscriptions` молча гасил истёкшие подписки:
человек узнавал о конце подписки, когда операции начинали отказывать «доступно
по подписке», а прогрев вставал. Теперь владелец получает два сообщения:
за несколько дней до конца и в момент, когда подписка закончилась, — оба с
кнопкой продления.

Повтор держит `db.notify_dedup_ok` (переживает рестарт). Ключ содержит дату
окончания: продлил подписку — у новой даты свой ключ, и следующее напоминание
придёт уже про неё.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone

import asyncpg

from services.logger import log_exc_swallow
from services.owner_time import fmt_local, owner_zone

log = logging.getLogger(__name__)

# За сколько дней до конца напоминать.
REMIND_DAYS = 3
# Сколько после окончания ещё сообщаем «подписка закончилась» (на случай, если
# процесс лежал в сам момент окончания).
EXPIRED_WINDOW_DAYS = 2
# Анти-повтор: одна дата окончания — одно сообщение каждого вида.
_DEDUP_S = 30 * 86400


def _renew_kb():
    from aiogram.utils.keyboard import InlineKeyboardBuilder

    from bot.callbacks import SubCb

    kb = InlineKeyboardBuilder()
    kb.button(text="💎 Продлить подписку", callback_data=SubCb(action="choose_plan", plan="paid"))
    return kb.as_markup()


def _as_utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt


def _shown(exp: datetime, zone) -> str:
    # Время в поясе владельца (services/owner_time); без пояса — UTC с пометкой.
    if zone is None:
        return exp.strftime("%d.%m.%Y %H:%M") + " UTC"
    return fmt_local(exp, zone)


def expiring_text(expires_at: datetime, now: datetime, zone=None) -> str:
    exp = _as_utc(expires_at)
    left = exp - now
    days = left.days
    if days >= 1:
        when = f"через {days} дн."
    else:
        hours = max(1, int(left.total_seconds() // 3600))
        when = f"через {hours} ч"
    return (
        "⏳ <b>Подписка скоро закончится</b>\n\n"
        f"Действует до <b>{_shown(exp, zone)}</b> — {when}.\n\n"
        "После окончания встанут прогрев аккаунтов и операции, доступные по "
        "подписке. Продлите заранее — новый срок добавится к текущему."
    )


def expired_text(expires_at: datetime, zone=None) -> str:
    exp = _as_utc(expires_at)
    return (
        "🔒 <b>Подписка закончилась</b>\n\n"
        f"Срок истёк {_shown(exp, zone)}. Прогрев аккаунтов "
        "приостановлен, операции по подписке недоступны.\n\n"
        "Планы прогрева и настройки сохранены: после продления всё продолжится "
        "с того же места."
    )


def _offer_lines() -> str:
    """Цены тарифов и скидки за срок — из тех же мест, что и счёт. ЧИСТАЯ."""
    from config import PERIOD_DISCOUNTS
    from services import tiers
    prices = ", ".join(f"«{tiers.name(t)}» {tiers.price_usd(t)} $" for t in tiers.TIERS)
    disc = ", ".join(f"за {m} мес. −{p}%" for m, p in sorted(PERIOD_DISCOUNTS.items()) if p)
    return f"Тарифы в месяц: {prices}." + (f" Оплата сразу за срок дешевле: {disc}." if disc else "")


def trial_expiring_text(expires_at: datetime, now: datetime, zone=None) -> str:
    """Конец ПРОБНОГО периода: человек ещё не платил, ему нужны цена и путь, а не
    слова о прогреве аккаунтов, которого у продавца с ботом может и не быть."""
    exp = _as_utc(expires_at)
    left = exp - now
    when = (f"через {left.days} дн." if left.days >= 1
            else f"через {max(1, int(left.total_seconds() // 3600))} ч")
    return (
        "⏳ <b>Пробный период скоро закончится</b>\n\n"
        f"Он действует до <b>{_shown(exp, zone)}</b> — {when}. Чтобы платные возможности "
        "работали и дальше, выберите тариф: новый срок добавится к текущему.\n\n"
        + _offer_lines()
    )


def trial_expired_text(expires_at: datetime, zone=None) -> str:
    exp = _as_utc(expires_at)
    return (
        "🔒 <b>Пробный период закончился</b>\n\n"
        f"Срок истёк {_shown(exp, zone)}. Настройки сохранены: после оплаты всё "
        "продолжится с того же места.\n\n" + _offer_lines()
    )


async def _trial_users(pool) -> set[int]:
    """Кто сейчас заканчивает именно пробный период: триал был и после него не платил."""
    try:
        rows = await pool.fetch(
            "SELECT t.owner_id FROM subscription_trials t "
            "WHERE t.expires_at > now() - make_interval(days => $1::int) "
            "AND NOT EXISTS (SELECT 1 FROM payments p WHERE p.user_id = t.owner_id "
            "AND p.status = 'confirmed' AND p.confirmed_at >= t.granted_at)",
            EXPIRED_WINDOW_DAYS + REMIND_DAYS)
        return {int(r["owner_id"]) for r in rows}
    except Exception:
        log_exc_swallow(log, "subscription_notices: триалы не прочитаны")
        return set()


async def _send_once(pool, bot, user_id: int, key: str, text: str) -> bool:
    from database import db

    if not await db.notify_dedup_ok(pool, user_id, key, _DEDUP_S):
        return False
    try:
        # Тема «Сервис» в личке, если владелец включил темы. Только личка:
        # продление и оплата — дело владельца, не участников группы тем.
        from services import notify_topics
        await notify_topics.send(pool, bot, user_id, "subscription", text, parse_mode="HTML",
                                 reply_markup=_renew_kb(), private_only=True)
        return True
    except Exception:
        # Отметку не снимаем: чаще всего бот заблокирован пользователем, и
        # повтор каждый час ничего не даст, кроме шума в логе.
        log_exc_swallow(log, "subscription_notices: сообщение не доставлено",
                        user_id=user_id)
        return False


async def run_once(pool: asyncpg.Pool, bot) -> dict:
    """Один проход: напомнить о скором конце и сообщить о закончившихся."""
    from bot.utils.subscription import is_platform_admin

    now = datetime.now(timezone.utc)
    sent = {"expiring": 0, "expired": 0}
    try:
        expiring = await pool.fetch(
            "SELECT user_id, expires_at FROM subscriptions "
            "WHERE is_active = true AND plan <> 'free' AND expires_at > now() "
            "AND expires_at <= now() + make_interval(days => $1::int)",
            REMIND_DAYS,
        )
        expired = await pool.fetch(
            "SELECT user_id, expires_at FROM subscriptions "
            "WHERE plan <> 'free' AND expires_at <= now() "
            "AND expires_at > now() - make_interval(days => $1::int)",
            EXPIRED_WINDOW_DAYS,
        )
    except Exception:
        log_exc_swallow(log, "subscription_notices: выборка подписок не удалась")
        return sent

    trials = await _trial_users(pool) if (expiring or expired) else set()
    for r in expiring:
        uid = int(r["user_id"])
        if is_platform_admin(uid):
            continue
        key = f"sub_expiring:{_as_utc(r['expires_at']).date().isoformat()}"
        zone = await owner_zone(pool, uid)
        text = (trial_expiring_text(r["expires_at"], now, zone) if uid in trials
                else expiring_text(r["expires_at"], now, zone))
        if await _send_once(pool, bot, uid, key, text):
            sent["expiring"] += 1
    for r in expired:
        uid = int(r["user_id"])
        if is_platform_admin(uid):
            continue
        key = f"sub_expired:{_as_utc(r['expires_at']).date().isoformat()}"
        zone = await owner_zone(pool, uid)
        text = (trial_expired_text(r["expires_at"], zone) if uid in trials
                else expired_text(r["expires_at"], zone))
        if await _send_once(pool, bot, uid, key, text):
            sent["expired"] += 1
    if sent["expiring"] or sent["expired"]:
        log.info("subscription_notices: %s", sent)
    return sent
