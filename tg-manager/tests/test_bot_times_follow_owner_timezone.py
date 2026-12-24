"""Регрессия: бот спрашивал и показывал время в UTC, мимо пояса владельца.

Что было сломано. Пояс владелец выбирает в мини-аппе (Настройки → Часовой пояс,
notification_settings.tz), и мини-апп считает время по нему. Бот жил в UTC:
«Введите дату и время запуска (UTC)», «Время серверное (UTC)», «Кулдаун до
14:00 UTC». Владелец в Киеве писал боту «15:30» и получал рассылку или пост в
17:30 по своему времени, а мини-апп показывал ту же рассылку на 17:30. Одно и
то же событие — два разных времени на двух экранах.

Теперь бот разбирает ввод и показывает время через services/owner_time в поясе
владельца; в базе по-прежнему UTC.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from services import owner_time

ROOT = Path(__file__).resolve().parent.parent
KYIV = ZoneInfo("Europe/Kyiv")


class _TzPool:
    """Отдаёт пояс владельца на SELECT tz FROM notification_settings."""

    def __init__(self, tz: str | None):
        self.tz = tz

    async def fetchval(self, query, *args):
        assert "notification_settings" in query
        return self.tz


def test_typed_time_is_read_in_owner_zone():
    now = datetime(2026, 12, 23, 10, 0, tzinfo=timezone.utc)   # 12:00 в Киеве
    got = owner_time.parse_local("25.12.2026 15:30", KYIV, now)
    assert got == datetime(2026, 12, 25, 13, 30, tzinfo=timezone.utc)
    got = owner_time.parse_local("25.12 15:30", KYIV, now)
    assert got == datetime(2026, 12, 25, 13, 30, tzinfo=timezone.utc)


def test_bare_time_is_the_next_such_moment_in_owner_zone():
    now = datetime(2026, 12, 23, 14, 0, tzinfo=timezone.utc)   # 16:00 в Киеве
    # 15:30 по Киеву сегодня уже прошло — значит завтра, а не «в прошлом».
    assert owner_time.parse_local("15:30", KYIV, now) == datetime(
        2026, 12, 24, 13, 30, tzinfo=timezone.utc)
    assert owner_time.parse_local("18:00", KYIV, now) == datetime(
        2026, 12, 23, 16, 0, tzinfo=timezone.utc)


def test_summer_time_is_respected():
    now = datetime(2026, 6, 1, 6, 0, tzinfo=timezone.utc)
    # Летом Киев — UTC+3.
    assert owner_time.parse_local("01.07.2026 15:30", KYIV, now) == datetime(
        2026, 7, 1, 12, 30, tzinfo=timezone.utc)


def test_garbage_is_rejected():
    assert owner_time.parse_local("завтра", KYIV) is None
    assert owner_time.parse_local("", KYIV) is None
    assert owner_time.parse_local("32.13.2026 25:61", KYIV) is None


def test_stored_utc_is_shown_in_owner_zone():
    stored = datetime(2026, 12, 25, 13, 30, tzinfo=timezone.utc)
    assert owner_time.fmt_local(stored, KYIV) == "25.12.2026 15:30"
    assert owner_time.fmt_local(stored, KYIV, year=False) == "25.12 15:30"
    # Наивное время из старого состояния бота — это UTC.
    assert owner_time.fmt_local(stored.replace(tzinfo=None), KYIV) == "25.12.2026 15:30"
    assert owner_time.fmt_local(None, KYIV) == "—"


async def test_owner_zone_comes_from_settings_with_product_default():
    assert (await owner_time.owner_zone(_TzPool("Europe/Kyiv"), 1)).key == "Europe/Kyiv"
    assert (await owner_time.owner_zone(_TzPool(None), 1)).key == "Europe/Moscow"
    assert (await owner_time.owner_zone(_TzPool("Not/AZone"), 1)).key == "Europe/Moscow"


def test_planner_parse_uses_owner_zone():
    from bot.handlers.botmother_menu import _parse_datetime
    got = _parse_datetime("25.12.2030 15:30", KYIV)
    assert got == datetime(2030, 12, 25, 13, 30, tzinfo=timezone.utc)


def test_snooze_note_uses_owner_zone():
    from bot.handlers.organism_nudge import format_until
    ts = datetime(2026, 12, 25, 13, 30, tzinfo=timezone.utc).timestamp()
    assert format_until(ts, KYIV) == "до 25.12 в 15:30"


# ── Бот больше не просит и не показывает время владельцу в UTC ────────────────

_OWNER_HANDLERS = (
    "bot/handlers/schedule.py",
    "bot/handlers/mass_publish.py",
    "bot/handlers/botmother_menu.py",
    "bot/handlers/accounts.py",
    "bot/handlers/health_dashboard.py",
)
# Подписи, по которым видно, что время для владельца дано в UTC.
_UTC_FOR_OWNER = re.compile(r"UTC</|\(UTC\)|в UTC|\} UTC|UTC \(МСК")


@pytest.mark.parametrize("rel", _OWNER_HANDLERS)
def test_owner_facing_handlers_do_not_speak_utc(rel):
    lines = [ln for ln in (ROOT / rel).read_text(encoding="utf-8").splitlines()
             if not ln.lstrip().startswith("#")]
    bad = [ln.strip() for ln in lines if _UTC_FOR_OWNER.search(ln)]
    assert not bad, f"{rel} показывает владельцу время в UTC: {bad[:3]}"


# ── Время в сообщениях бота — в поясе владельца текущего апдейта ──────────────

def test_when_uses_the_owner_zone_of_the_update_and_utc_outside_it():
    stored = datetime(2026, 12, 25, 13, 30, tzinfo=timezone.utc)
    assert owner_time.when(stored) == "25.12 13:30"          # вне апдейта — как было
    token = owner_time.set_zone(KYIV)
    try:
        assert owner_time.when(stored) == "25.12 15:30"
        assert owner_time.when_y(stored) == "25.12.2026 15:30"
        assert owner_time.when(None) == "—"
    finally:
        owner_time.reset_zone(token)
    assert owner_time.when(stored) == "25.12 13:30"


async def test_middleware_sets_the_owner_zone_for_the_handler():
    from types import SimpleNamespace

    from bot.middlewares.owner_zone import OwnerZoneMiddleware

    seen = []

    async def handler(event, data):
        seen.append(owner_time.when(datetime(2026, 12, 25, 13, 30, tzinfo=timezone.utc)))

    await OwnerZoneMiddleware()(handler, object(), {
        "event_from_user": SimpleNamespace(id=7), "pool": _TzPool("Europe/Kyiv")})
    assert seen == ["25.12 15:30"]
    assert owner_time.when(datetime(2026, 12, 25, 13, 30, tzinfo=timezone.utc)) == "25.12 13:30"


def test_middleware_is_registered_for_messages_and_buttons():
    main = (ROOT / "main.py").read_text(encoding="utf-8")
    assert "dp.message.middleware(OwnerZoneMiddleware())" in main
    assert "dp.callback_query.middleware(OwnerZoneMiddleware())" in main


# Где время в боте ещё пишется мимо пояса владельца: только экраны админа
# платформы (там время подписано как UTC) и чистая функция заглушки нуджа,
# которой пояс передают явно.
_DIRECT_TIME_ALLOWED = {"bot/handlers/admin.py": 7, "bot/handlers/organism_nudge.py": 1}
_DIRECT_TIME = re.compile(r"strftime\(['\"][^'\"]*%H:%M|\{[^{}]*:%[^{}]*%H:%M\}")


def test_bot_messages_do_not_format_times_past_the_owner_zone():
    found = {}
    for p in sorted((ROOT / "bot" / "handlers").glob("*.py")):
        rel = f"bot/handlers/{p.name}"
        n = sum(1 for ln in p.read_text(encoding="utf-8").splitlines()
                if _DIRECT_TIME.search(ln) and "%Y-%m-%d" not in ln)
        if n:
            found[rel] = n
    extra = {k: v for k, v in found.items() if v > _DIRECT_TIME_ALLOWED.get(k, 0)}
    assert not extra, (
        f"время в сообщении бота мимо пояса владельца, пишите owner_time.when(): {extra}")
