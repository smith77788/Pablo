"""Регрессия: профиль человека в мини-аппе писал «был(а) 28.12.2026 14:05 UTC».

Владелец в Киеве видел время на два часа раньше своих часов. Теперь «был(а) в
сети» в поясе владельца (services/owner_time); без пояса — как раньше, с UTC.
"""
from __future__ import annotations

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from services import account_console


class UserStatusOffline:  # имя класса — как у Telethon
    def __init__(self, was_online):
        self.was_online = was_online


AT = datetime(2026, 12, 28, 12, 5, tzinfo=timezone.utc)


def test_last_seen_uses_owner_zone():
    assert account_console._status_label(UserStatusOffline(AT), ZoneInfo("Europe/Kyiv")) \
        == "был(а) 28.12.2026 14:05"


def test_last_seen_without_zone_still_says_utc():
    assert account_console._status_label(UserStatusOffline(AT)) == "был(а) 28.12.2026 12:05 UTC"
