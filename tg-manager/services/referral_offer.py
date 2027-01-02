"""Предложить поделиться ссылкой тому, у кого Infragram уже дал первый результат.

ЗАЧЕМ. Реферальная программа есть (services/referral_commission: доля с каждой
оплаты приглашённого днями подписки), но о ней человек узнаёт, только если сам
найдёт раздел. Лучший момент попросить — когда продукт уже сработал: первый
результат записан в onboarding_progress.activated_at. Здесь — одно сообщение,
один раз за всю жизнь, через сутки после первого результата, днём по Киеву,
с готовой ссылкой и кнопкой «Поделиться».

Кому: есть первый результат (от 1 до 14 дней назад), не администратор, советы
не отключены (db.notify_if_enabled с настройкой «advice»), доля реферера больше
нуля. Повтор держит db.notify_dedup_ok — ключ занимается ДО отправки.
Запускается тактом агента Infragram (services/platform_agent) и без
PLATFORM_AGENT=on не делает ничего.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from urllib.parse import quote

log = logging.getLogger(__name__)

BATCH = 50
HOURS_LOCAL = (11, 20)
DEDUP_KEY = "referral_offer:first_result"
_DEDUP_S = 10 * 365 * 86400

_DUE_SQL = """
SELECT o.owner_id FROM onboarding_progress o
 WHERE o.activated_at <= now() - interval '1 day'
   AND o.activated_at > now() - interval '14 days'
   AND NOT EXISTS (SELECT 1 FROM notification_dedup d WHERE d.user_id = o.owner_id
                    AND d.dedup_key = $1)
 ORDER BY o.activated_at
 LIMIT $2
"""


def offer_text(pct: int, link: str) -> str:
    """Текст предложения. ЧИСТАЯ."""
    return ("🎁 <b>Infragram уже работает на вас</b>\n\n"
            "Если знаете, кому он тоже пригодится, поделитесь своей ссылкой. С каждой оплаты "
            f"приглашённого вы получаете {pct}% её срока днями своей подписки, пока он платит.\n\n"
            f"Ваша ссылка: {link}")


def share_url(link: str) -> str:
    """Кнопка «Поделиться» в Telegram. ЧИСТАЯ."""
    from services import trial
    days = trial.trial_days()
    text = "Веду продажи в Telegram через Infragram" + (
        f", попробуйте {days} дней бесплатно" if days else "")
    return f"https://t.me/share/url?url={quote(link, safe='')}&text={quote(text, safe='')}"


async def _due(pool) -> list[int]:
    try:
        rows = await pool.fetch(_DUE_SQL, DEDUP_KEY, BATCH)
    except Exception:
        log.warning("referral_offer: выборка не прошла", exc_info=True)
        return []
    return [int(r["owner_id"]) for r in rows]


async def run_once(pool, bot, now: datetime | None = None) -> int:
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

    from database import db
    from services import platform_acquisition as pacq
    from services import platform_agent, referral_commission
    now = now or datetime.now(timezone.utc)
    if not HOURS_LOCAL[0] <= now.astimezone(platform_agent._local_tz()).hour < HOURS_LOCAL[1]:
        return 0
    pct = referral_commission.commission_pct()
    if pct <= 0:
        return 0
    username = await pacq.main_bot_username()
    if not username:
        return 0
    sent = 0
    for uid in await _due(pool):
        if pacq.is_platform_owner(uid):
            continue
        if not await db.notify_dedup_ok(pool, uid, DEDUP_KEY, _DEDUP_S):
            continue
        try:
            code = await db.get_or_create_referral_code(pool, uid)
        except Exception:
            log.warning("referral_offer: код не получен uid=%s", uid, exc_info=True)
            continue
        link = f"https://t.me/{username}?start={code}"
        kb = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="📤 Поделиться ссылкой", url=share_url(link))]])
        try:
            await db.notify_if_enabled(pool, bot, uid, "advice", offer_text(pct, link),
                                       reply_markup=kb, dedup_key=DEDUP_KEY)
            sent += 1
        except Exception:
            log.warning("referral_offer: не отправлено uid=%s", uid, exc_info=True)
        await asyncio.sleep(0.05)
    if sent:
        log.info("referral_offer: предложений отправлено: %d", sent)
    return sent
