"""Время владельцу — в его часах, а не в UTC.

ЧТО БЫЛО. Срок напоминания по сделке ложился в историю строкой
«Напоминание на 21.12.2026 07:00 UTC», хотя владелец выбирал 09:00 у себя на
экране: экран живёт в часах устройства, журнал печатал UTC. То же в журнале
реабилитации аккаунта («выйдет из блокировки … UTC»). Человек видел два разных
времени одного события и не знал, какому верить. Замысел 8: продукт не врёт.

КАК ТЕПЕРЬ. Одна дверь на весь продукт. ``stamp`` печатает время в поясе
владельца (``notification_settings.tz``, по умолчанию — Киев), подписывая его
словами «по вашему времени», чтобы догадываться не приходилось. Пояс не
прочитался — печатаем UTC и честно пишем «UTC»: соврать «по вашему» в этом
случае хуже, чем сказать про UTC.

``fmt`` — чистая, её проверяют без базы.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone

log = logging.getLogger(__name__)

MINE = "по вашему времени"


def fmt(when: datetime, tz=None) -> str:
    """«21.12.2026 09:00 по вашему времени» или «… 07:00 UTC» без пояса."""
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    if tz is None:
        return when.astimezone(timezone.utc).strftime("%d.%m.%Y %H:%M") + " UTC"
    return when.astimezone(tz).strftime("%d.%m.%Y %H:%M") + " " + MINE


async def stamp(pool, owner_id: int, when: datetime) -> str:
    """То же, но пояс берётся у владельца. Сбой чтения — не потеря строки."""
    tz = None
    try:
        # Именно СВОЙ пояс, а не общий запасной: owner_tz подставляет Киев всем,
        # у кого настройки нет, и подпись «по вашему времени» стала бы враньём
        # для владельца из другого пояса. Нет настройки — печатаем UTC.
        from services.quiet_hours import tz_or_default, valid_tz
        name = valid_tz(await pool.fetchval(
            "SELECT tz FROM notification_settings WHERE user_id=$1", int(owner_id)))
        tz = tz_or_default(name) if name else None
    except Exception:
        log.warning("owner_clock: пояс владельца %s не прочитан", owner_id,
                    exc_info=True)
    return fmt(when, tz)
