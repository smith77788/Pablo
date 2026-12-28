"""Анти-фрод реферальной программы: отсечение свежих/повторных аккаунтов.

ЗАЧЕМ. Ссылка `inv_` давала новичку приветственный бонус (дни подписки) БЕЗ
единой проверки — в отличие от триала, который сверяет повторное использование
аккаунтов. Схема накрутки: владелец заводит пачку свежих Telegram-аккаунтов,
переходит по своей `inv_`-ссылке с каждого и собирает бонусы. Тем же способом
набивались «активные» приглашённые для уровней реферальных наград (создать
бота в BotFather бесплатно).

ЗАЩИТА. Самый дешёвый сильный сигнал фермы — возраст аккаунта: id Telegram
растут во времени, и `tg_userid_date` оценивает дату регистрации по user_id.
Свежий аккаунт (моложе порога) к реферальным деньгам не допускается:
приветственный бонус не выдаётся, «активным» приглашённым такой аккаунт не
считается. Честный новичок с настоящим аккаунтом порог проходит и получает всё;
а совсем новый аккаунт всё равно получает обычный триал — закрывается только
БОНУС, а не доступ к продукту.

Порог — env `REFERRAL_MIN_ACCOUNT_AGE_DAYS` (по умолчанию 30). 0 — проверка
выключена (вернуть прежнее поведение). Функции чистые: тестируются напрямую
(кроме accept, которая записывает приглашение).
"""
from __future__ import annotations

import logging
import os
from datetime import datetime, timezone

log = logging.getLogger(__name__)

_DEFAULT_MIN_AGE_DAYS = 30


def min_account_age_days() -> int:
    """Минимальный возраст аккаунта для реферального бонуса (env, дней; 0 — выкл)."""
    raw = (os.getenv("REFERRAL_MIN_ACCOUNT_AGE_DAYS") or "").strip()
    if not raw:
        return _DEFAULT_MIN_AGE_DAYS
    try:
        return max(0, min(365, int(raw)))
    except ValueError:
        log.warning("referral_guard: bad REFERRAL_MIN_ACCOUNT_AGE_DAYS=%r — using %s",
                    raw, _DEFAULT_MIN_AGE_DAYS)
        return _DEFAULT_MIN_AGE_DAYS


def account_age_days(user_id: int, now: datetime | None = None) -> float | None:
    """Оценка возраста аккаунта в днях по user_id. None — оценить нельзя. ЧИСТАЯ."""
    try:
        from services.tg_userid_date import estimate_registration_ts
    except Exception:
        return None
    try:
        ts = estimate_registration_ts(int(user_id))
    except Exception:
        return None
    if ts is None:
        return None
    now = now or datetime.now(timezone.utc)
    return (now.timestamp() - float(ts)) / 86400.0


def is_fresh_account(user_id: int, now: datetime | None = None,
                     min_days: int | None = None) -> bool:
    """Свежий ли аккаунт для реферальных целей (моложе порога). ЧИСТАЯ.

    Порог 0 → проверка выключена, никогда не «свежий». Оценка возраста
    невозможна → НЕ свежий (fail-open: не наказываем за неизвестность, бонус
    по-прежнему отсекается только у явно новых id).
    """
    md = min_account_age_days() if min_days is None else int(min_days)
    if md <= 0:
        return False
    age = account_age_days(user_id, now)
    if age is None:
        return False
    return age < md


def bonus_allowed(user_id: int, now: datetime | None = None,
                  min_days: int | None = None) -> bool:
    """Можно ли выдать реферальный бонус/зачёт этому аккаунту. ЧИСТАЯ."""
    return not is_fresh_account(user_id, now, min_days)


async def accept(pool, referrer_id: int | None, uid: int, bot) -> None:
    """Записать приглашение нового человека и выдать ему приветственный бонус.

    Свежему аккаунту бонус (дни подписки) не выдаём — это главный сигнал фермы,
    набивающей бонусы с пачки новых аккаунтов. Обычный триал при этом не трогаем.
    """
    from database import db

    if not referrer_id or referrer_id == uid:
        return
    recorded = await db.record_platform_referral(pool, referrer_id, uid)
    if recorded and bonus_allowed(uid):
        await db.give_welcome_bonus(pool, uid, bot)
    elif recorded:
        log.info("referral: приветственный бонус пропущен — свежий аккаунт uid=%s", uid)
