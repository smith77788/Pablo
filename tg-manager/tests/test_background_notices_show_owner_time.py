"""Регрессия: фоновые сообщения владельцу писали время в UTC.

«Подписка действует до 25.12.2026 10:00 UTC», «запуск запланирован до 24.12 14:00
UTC», «Жду ИИ… продолжу в 14:05 UTC»: у владельца в Киеве это на два часа раньше,
чем он видит на часах. Теперь время в его поясе (services/owner_time).
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from services import op_screen, subscription_notices

KYIV = ZoneInfo("Europe/Kyiv")
AT = datetime(2026, 12, 25, 10, 0, tzinfo=timezone.utc)  # 12:00 в Киеве


def test_subscription_notices_use_owner_zone():
    soon = subscription_notices.expiring_text(AT, AT - timedelta(days=2), KYIV)
    gone = subscription_notices.expired_text(AT, KYIV)
    for text in (soon, gone):
        assert "25.12.2026 12:00" in text
        assert "UTC" not in text


def test_subscription_notice_without_zone_still_says_utc():
    assert "10:00 UTC" in subscription_notices.expired_text(AT)


def test_operation_deferral_uses_owner_zone():
    d = {"lifecycle": "waiting", "created_at": AT - timedelta(hours=1),
         "scheduled_for": AT, "error_msg": ""}
    texts = [e["text"] for e in op_screen.history(d, AT - timedelta(minutes=30), KYIV)]
    deferred = [t for t in texts if "Запуск запланирован" in t]
    assert deferred == ["Запуск запланирован до 25.12 12:00"]


def test_channel_admin_ai_wait_uses_owner_zone(monkeypatch):
    from services import channel_admin, owner_time

    written = []

    class _Pool:
        async def execute(self, sql, *args):
            written.append(args)

    async def zone(pool, uid):
        return KYIV

    async def no_log(*a, **k):
        return None

    monkeypatch.setattr(owner_time, "owner_zone", zone)
    monkeypatch.setattr(channel_admin, "log_event", no_log)
    monkeypatch.setattr(channel_admin, "into_window", lambda at, admin: at)
    admin = {"owner_id": 7, "channel_id": 8, "last_error": ""}
    asyncio.run(channel_admin._wait_ai(_Pool(), admin, AT, AT - timedelta(minutes=30)))
    msg = written[0][-1]
    assert msg.endswith("продолжу в 12:00"), msg
