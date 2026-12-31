"""«Вернусь к этому позже» для разговора во «Входящих».

РАЗРЫВ, который это закрывает. Разговор без ответа висел в «Ждут ответа», а
через сутки получал значок «ждёт дольше суток». Сказать «я вернусь к этому
завтра» было нечем: оставались «прочитано» (неправда — ответа не было) и ответ
прямо сейчас. Значок продолжал звать, и среди таких разговоров терялись те, кто
ждёт на самом деле.

Отложенный разговор НЕ исчезает и НЕ считается отвеченным. Он уходит из «ждут
ответа» до срока и возвращается туда сам, когда срок прошёл: решение владельца
временное, и система не делает вид, что дело закрыто.

Чистые функции (`hide_snoozed`, `until_words`, `period_until`) живут здесь же:
их проверяет тест без базы, а экран и бот берут одни и те же слова.
"""
from __future__ import annotations

import logging
import math
from datetime import datetime, timedelta, timezone

log = logging.getLogger(__name__)

# Пресеты экрана: столько часов и такими словами. Больше трёх месяцев отложить
# нельзя — это уже не «позже», а молчание, и оно должно называться иначе.
PERIODS: dict[str, tuple[int, str]] = {
    "3h": (3, "на 3 часа"),
    "1d": (24, "на сутки"),
    "3d": (72, "на 3 дня"),
    "7d": (168, "на неделю"),
}
MAX_HOURS = 24 * 90


def period_until(period: str, now: datetime | None = None) -> datetime | None:
    """Срок по пресету. ЧИСТАЯ. Неизвестный пресет — None, а не «сейчас»."""
    row = PERIODS.get(str(period or "").strip())
    if not row:
        return None
    base = now or datetime.now(timezone.utc)
    return base + timedelta(hours=row[0])


def until_words(until_at, now: datetime | None = None) -> str:
    """«вернётся через 2 ч», «вернётся завтра», «срок прошёл». ЧИСТАЯ.

    Экран показывает срок словами, а не меткой времени: владельцу важно «когда
    вернётся», а не точная секунда. Пустая строка — когда сказать нечего.
    """
    if not isinstance(until_at, datetime):
        return ""
    base = now or datetime.now(timezone.utc)
    if until_at.tzinfo is None:
        until_at = until_at.replace(tzinfo=timezone.utc)
    if base.tzinfo is None:
        base = base.replace(tzinfo=timezone.utc)
    left = until_at - base
    # Округляем ВВЕРХ: «отложить на сутки» теряет доли секунды, пока ответ
    # доедет до экрана, и при округлении вниз сутки превращались в «23 ч».
    mins = int(math.ceil(left.total_seconds() / 60))
    if mins <= 0:
        return "срок прошёл"
    if mins < 60:
        return f"вернётся через {mins} мин"
    hours = mins // 60
    if hours < 24:
        return f"вернётся через {hours} ч"
    days = hours // 24
    if days == 1:
        return "вернётся завтра"
    return f"вернётся через {days} дн"


def hide_snoozed(threads: list[dict], snoozed: dict, now: datetime | None = None) -> list[dict]:
    """Убрать из списка разговоры, отложенные до будущего срока. ЧИСТАЯ.

    Срок, который уже прошёл, не прячет ничего: разговор вернулся сам.
    """
    base = now or datetime.now(timezone.utc)
    out = []
    for t in threads:
        until = (snoozed or {}).get(t.get("peer_user_id"))
        if isinstance(until, dict):
            until = until.get("until_at")
        if isinstance(until, datetime):
            u = until if until.tzinfo else until.replace(tzinfo=timezone.utc)
            if u > base:
                continue
        out.append(t)
    return out


def only_snoozed(threads: list[dict], snoozed: dict, now: datetime | None = None) -> list[dict]:
    """Только отложенные с НЕ прошедшим сроком. ЧИСТАЯ.

    Обратная сторона `hide_snoozed`: без неё отложенный разговор можно было
    найти только пролистав весь ящик, то есть «отложил» значило «потерял из
    виду».
    """
    base = now or datetime.now(timezone.utc)
    hidden = {t.get("peer_user_id") for t in hide_snoozed(threads, snoozed, base)}
    return [t for t in threads if t.get("peer_user_id") not in hidden]


async def set_snooze(pool, owner_id: int, peer_user_id: int, until_at: datetime,
                     note: str = "") -> datetime:
    """Отложить разговор до срока. Повтор сдвигает срок, а не плодит строки."""
    if not isinstance(until_at, datetime):
        raise ValueError("не указан срок")
    until = until_at if until_at.tzinfo else until_at.replace(tzinfo=timezone.utc)
    now = datetime.now(timezone.utc)
    if until <= now:
        raise ValueError("срок уже прошёл — выберите время в будущем")
    if until > now + timedelta(hours=MAX_HOURS):
        raise ValueError("отложить можно не больше чем на 90 дней")
    row = await pool.fetchrow(
        "INSERT INTO inbox_snoozes(owner_id, peer_user_id, until_at, note) "
        "VALUES($1,$2,$3,$4) ON CONFLICT (owner_id, peer_user_id) DO UPDATE "
        "SET until_at=EXCLUDED.until_at, note=EXCLUDED.note "
        "RETURNING until_at",
        int(owner_id), int(peer_user_id), until, str(note or "")[:200])
    return row["until_at"]


async def wake(pool, owner_id: int, peer_user_id: int) -> bool:
    """Вернуть разговор в «ждут ответа» прямо сейчас."""
    row = await pool.fetchrow(
        "DELETE FROM inbox_snoozes WHERE owner_id=$1 AND peer_user_id=$2 RETURNING peer_user_id",
        int(owner_id), int(peer_user_id))
    return bool(row)


async def active(pool, owner_id: int) -> dict:
    """Отложенные разговоры владельца: {peer_user_id: {until_at, note}}.

    Сбой чтения не превращает отложенные разговоры в «нет отложенных» молча:
    он виден в логе, а список возвращается пустым — тогда разговоры просто
    остаются на виду. Это безопасная сторона: потерять человека хуже, чем
    показать его раньше срока.
    """
    try:
        rows = await pool.fetch(
            "SELECT peer_user_id, until_at, note FROM inbox_snoozes WHERE owner_id=$1",
            int(owner_id))
    except Exception:
        log.warning("inbox_snooze: отложенные не прочитаны owner=%s", owner_id, exc_info=True)
        return {}
    return {int(r["peer_user_id"]): {"until_at": r["until_at"], "note": r["note"] or ""}
            for r in rows or ()}
