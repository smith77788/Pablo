"""Время владельца: один пояс для всего, что бот показывает и спрашивает.

Зачем. Пояс владелец выбирает в мини-аппе (Настройки → Часовой пояс, хранится
в notification_settings.tz). Мини-апп считает время по нему и по устройству, а
бот жил в UTC: «Введите время (UTC)», «Кулдаун до 14:00 UTC». Владелец в Киеве
писал боту «15:30» и получал рассылку в 17:30 по своему времени, а в мини-аппе
та же рассылка показывалась на 17:30. Одно событие, два разных времени на двух
экранах — и запуск не тогда, когда человек просил.

Здесь одна дверь: прочитать пояс владельца, разобрать введённое им время как
местное и показать любое время из базы в его поясе. В базе по-прежнему UTC.
"""
from __future__ import annotations

import contextvars
import logging
from datetime import datetime, timedelta, timezone
from typing import Optional
from zoneinfo import ZoneInfo

from services.quiet_hours import DEFAULT_TZ, tz_or_default

log = logging.getLogger(__name__)

_FORMATS_WITH_DATE = ("%d.%m.%Y %H:%M", "%d.%m %H:%M")


async def owner_zone(pool, owner_id: int) -> ZoneInfo:
    """Пояс владельца из настроек; нет строки или сбой чтения — пояс продукта."""
    name = None
    try:
        name = await pool.fetchval(
            "SELECT tz FROM notification_settings WHERE user_id=$1", int(owner_id))
    except Exception:
        log.debug("owner_time: пояс владельца не прочитан uid=%s", owner_id, exc_info=True)
    # В колонке может лежать что угодно (чужая запись, заглушка в тесте):
    # tz_or_default зовёт .strip(), и не-строка роняла бы тревогу целиком.
    return tz_or_default(name if isinstance(name, str) else None)


def zone_name(zone: ZoneInfo) -> str:
    """«Europe/Kyiv» → «Kyiv»: в подсказке человеку хватает города."""
    key = getattr(zone, "key", "") or DEFAULT_TZ
    return key.rsplit("/", 1)[-1].replace("_", " ")


def zone_hint(zone: ZoneInfo) -> str:
    return f"по вашему времени ({zone_name(zone)})"


def _aware_utc(dt: datetime) -> datetime:
    # В базе и в состоянии бота наивное время всегда было UTC.
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt


def parse_local(raw: str, zone: ZoneInfo,
                now_utc: Optional[datetime] = None) -> Optional[datetime]:
    """Разобрать «25.12.2026 15:30», «25.12 15:30» или «15:30» как местное время
    владельца. Возвращает время в UTC (aware) или None.

    «15:30» без даты — ближайшие 15:30: сегодня, а если уже прошло — завтра.
    «25.12 15:30» без года — этот год по местному календарю.
    """
    text = (raw or "").strip()
    if not text:
        return None
    now_local = _aware_utc(now_utc or datetime.now(timezone.utc)).astimezone(zone)
    local: Optional[datetime] = None
    for fmt in _FORMATS_WITH_DATE:
        try:
            if "%Y" in fmt:
                local = datetime.strptime(text, fmt)
            else:
                local = datetime.strptime(f"{text}.{now_local.year}", f"{fmt}.%Y")
            break
        except ValueError:
            continue
    if local is None:
        try:
            t = datetime.strptime(text, "%H:%M")
        except ValueError:
            return None
        local = now_local.replace(hour=t.hour, minute=t.minute, second=0,
                                  microsecond=0, tzinfo=None)
        if local.replace(tzinfo=zone) <= now_local:
            local += timedelta(days=1)
    return local.replace(tzinfo=zone).astimezone(timezone.utc)


def fmt_local(dt: Optional[datetime], zone: ZoneInfo, *, year: bool = True) -> str:
    """Время из базы (UTC) в поясе владельца: «25.12.2026 17:30»."""
    if dt is None:
        return "—"
    local = _aware_utc(dt).astimezone(zone)
    return local.strftime("%d.%m.%Y %H:%M" if year else "%d.%m %H:%M")


async def show(pool, owner_id: int, dt: Optional[datetime], year: bool = True) -> str:
    """Короткая форма для обработчиков: пояс владельца + формат одним вызовом."""
    return fmt_local(dt, await owner_zone(pool, owner_id), year=year)


# ── Пояс владельца на время одного апдейта бота ─────────────────────────────
# Бот показывал время из базы как есть, то есть в UTC без пометки: «создана
# 14:05» у владельца в Киеве значило 16:05. Middleware (bot/middlewares/
# owner_zone.py) кладёт пояс владельца сюда на время обработки апдейта, и
# обработчики пишут when(dt) вместо dt.strftime(...) — без pool и uid под рукой.
_ZONE: contextvars.ContextVar[ZoneInfo | None] = contextvars.ContextVar(
    "owner_zone", default=None)


def set_zone(zone: Optional[ZoneInfo]):
    return _ZONE.set(zone)


def reset_zone(token) -> None:
    _ZONE.reset(token)


def when(dt: Optional[datetime], fmt: str = "%d.%m %H:%M") -> str:
    """Время из базы в поясе владельца текущего апдейта.

    Вне апдейта (фоновые рассылки, тесты без middleware) — UTC, как было: там
    владелец неизвестен, и придумывать ему пояс нельзя.
    """
    if dt is None:
        return "—"
    return _aware_utc(dt).astimezone(_ZONE.get() or timezone.utc).strftime(fmt)


def hour_label(hour: int) -> str:
    """Час из базы (UTC) по часам владельца текущего апдейта: 14 → «16:00».

    Вне апдейта пояс неизвестен — «14:00 UTC» с пометкой, чтобы час не врал.
    Пояс с получасом (Индия) даёт «19:30»."""
    zone = _ZONE.get()
    at = datetime.now(timezone.utc).replace(hour=int(hour) % 24, minute=0,
                                            second=0, microsecond=0)
    if zone is None:
        return at.strftime("%H:%M UTC")
    return at.astimezone(zone).strftime("%H:%M")


def zone_is_known() -> bool:
    """Есть ли пояс владельца у текущего апдейта (для подписей «(UTC)»)."""
    return _ZONE.get() is not None


def when_y(dt: Optional[datetime]) -> str:
    """when() с годом: «25.12.2026 17:30»."""
    return when(dt, "%d.%m.%Y %H:%M")
