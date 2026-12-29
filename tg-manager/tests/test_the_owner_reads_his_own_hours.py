"""Время владельцу печатают в его часах, а не в UTC (круг 35, улучшение 5).

Владелец выбирал напоминание на 09:00 у себя на экране, а в историю сделки
ложилось «07:00 UTC»: два времени одного события. Единая дверь —
services/owner_clock.py.
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from services import owner_clock as oc

ROOT = Path(__file__).resolve().parents[1]
WHEN = datetime(2026, 12, 21, 7, 0, tzinfo=timezone.utc)


def test_час_печатают_в_поясе_владельца():
    assert oc.fmt(WHEN, ZoneInfo("Europe/Kyiv")) == "21.12.2026 09:00 по вашему времени"


def test_без_пояса_честно_пишут_utc():
    out = oc.fmt(WHEN, None)
    assert out == "21.12.2026 07:00 UTC"
    assert oc.MINE not in out, "соврать «по вашему» без пояса хуже, чем сказать UTC"


def test_наивное_время_считают_utc_а_не_местным():
    assert oc.fmt(datetime(2026, 12, 21, 7, 0), ZoneInfo("Europe/Kyiv")).endswith("09:00 по вашему времени")


def test_другой_пояс_другой_час():
    assert oc.fmt(WHEN, ZoneInfo("Asia/Almaty")).startswith("21.12.2026 12:00")


@pytest.mark.asyncio
async def test_свой_пояс_берут_из_настроек():
    class _Pool:
        async def fetchval(self, *a, **k):
            return "Asia/Almaty"

    assert await oc.stamp(_Pool(), 1, WHEN) == "21.12.2026 12:00 по вашему времени"


@pytest.mark.asyncio
async def test_без_настройки_пояса_печатают_utc_а_не_общий_запасной():
    class _Pool:
        async def fetchval(self, *a, **k):
            return None

    out = await oc.stamp(_Pool(), 1, WHEN)
    assert out == "21.12.2026 07:00 UTC", "Киев всем подряд — это враньё"


@pytest.mark.asyncio
async def test_сбой_чтения_пояса_не_теряет_строку():
    class _Pool:
        async def fetchval(self, *a, **k):
            raise RuntimeError("база недоступна")

    out = await oc.stamp(_Pool(), 1, WHEN)
    assert out.endswith("UTC") and "21.12.2026" in out


def test_в_журнале_сделки_и_реабилитации_нет_голого_utc():
    for name in ("mini_app_broadcast.py", "account_rehab.py"):
        src = (ROOT / "services" / name).read_text("utf-8")
        assert '.strftime("%d.%m.%Y %H:%M UTC")' not in src, name
        assert "owner_clock" in src, name
    src = (ROOT / "services" / "mini_app_broadcast.py").read_text("utf-8")
    i = src.index("Напоминание на ")
    assert "_oc.stamp(pool, int(uid), remind_dt)" in src[i - 200:i + 200]
