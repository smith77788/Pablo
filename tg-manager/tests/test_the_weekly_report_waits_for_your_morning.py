"""Недельный и дневной отчёты приходят утром ВЛАДЕЛЬЦА.

Окно отчёта считалось по UTC: «утро понедельника» было утром в Лондоне.
Владельцу в Киеве отчёт приходил к обеду, в Алматы — вечером, а «сегодня» для
ключа повтора кончалось у него в шесть вечера. Остальной продукт давно живёт
по часам владельца (services/owner_time.py).
"""
from __future__ import annotations

import asyncio
import datetime as dt
from pathlib import Path
from zoneinfo import ZoneInfo

from services import weekly_report as wr

ROOT = Path(__file__).resolve().parents[1]

MON_06_UTC = dt.datetime(2026, 11, 2, 6, 0, tzinfo=dt.timezone.utc)
KYIV = ZoneInfo("Europe/Kyiv")
ALMATY = ZoneInfo("Asia/Almaty")      # +05
LA = ZoneInfo("America/Los_Angeles")  # -08


def test_окно_считается_по_часам_владельца():
    # 06:00 UTC: в Киеве восемь утра (рано), в Алматы — одиннадцать (пора).
    assert wr.in_window(MON_06_UTC, KYIV) is False
    assert wr.in_window(MON_06_UTC, ALMATY) is True
    # Тот же момент в Лос-Анджелесе — ещё воскресная ночь: не понедельник.
    assert wr.in_window(MON_06_UTC, LA) is False


def test_без_пояса_поведение_прежнее():
    assert wr.in_window(MON_06_UTC.replace(hour=9)) is True
    assert wr.in_window(MON_06_UTC.replace(hour=12)) is False
    assert wr.local_now(MON_06_UTC) is MON_06_UTC


def test_сломанный_пояс_не_отменяет_отчёт():
    class Broken(dt.tzinfo):
        def utcoffset(self, _dt):
            raise RuntimeError("битый пояс")

    assert wr.local_now(MON_06_UTC, Broken()) == MON_06_UTC, (
        "сбой пояса оставляет UTC, а не отменяет утро")


def test_дневное_окно_не_путает_понедельник_владельца():
    # 20:00 UTC воскресенья — это уже утро понедельника в Алматы: дневная
    # сводка в этот день не идёт, потому что идёт недельный отчёт.
    sun_20 = dt.datetime(2026, 11, 1, 20, 0, tzinfo=dt.timezone.utc)
    assert wr.local_now(sun_20, ALMATY).weekday() == 0, "в Алматы уже понедельник"
    assert wr.in_daily_window(sun_20, ALMATY) is False
    # Ранний час — ещё не утро: отчёт уйдёт в девять по его часам, то есть в
    # 04:00 UTC, и это тот же его понедельник.
    mon_04 = dt.datetime(2026, 11, 2, 4, 0, tzinfo=dt.timezone.utc)
    assert wr.in_window(mon_04, ALMATY) is True
    assert wr.in_daily_window(mon_04, ALMATY) is False
    assert wr.week_key(sun_20, ALMATY) == wr.week_key(mon_04, ALMATY)


def test_ключ_повтора_считается_по_местной_дате():
    # 21:00 UTC и 01:00 UTC следующих суток — один местный день в Алматы.
    late = dt.datetime(2026, 11, 3, 21, 0, tzinfo=dt.timezone.utc)
    nxt = dt.datetime(2026, 11, 4, 1, 0, tzinfo=dt.timezone.utc)
    assert wr.day_key(late, ALMATY) == wr.day_key(nxt, ALMATY), (
        "две сводки в один день владельца — это дубль")
    assert wr.day_key(late) != wr.day_key(nxt), "без пояса ключ прежний, по UTC"
    assert wr.week_key(MON_06_UTC, LA).endswith("W44"), (
        "в Лос-Анджелесе этот момент — ещё прошлая неделя")
    assert wr.week_key(MON_06_UTC, ALMATY).endswith("W45")


def test_сбой_чтения_пояса_не_ломает_отправку():
    class Broken:
        async def fetchval(self, *a):
            raise RuntimeError("нет связи")

    loop = asyncio.new_event_loop()
    try:
        zone = loop.run_until_complete(wr.owner_zone(Broken(), 42))
    finally:
        loop.close()
    # owner_time возвращает пояс продукта: отчёт уйдёт, пусть и не по часам.
    assert zone is not None


def test_отправка_спрашивает_пояс_а_окно_и_ключ_его_учитывают():
    src = (ROOT / "services" / "weekly_report.py").read_text("utf-8")
    for fn in ("maybe_send", "maybe_send_daily"):
        i = src.index(f"async def {fn}(")
        body = src[i:i + 1400]
        assert "zone = await owner_zone(pool, owner_id)" in body, fn
        assert "(now, zone)" in body, f"{fn}: окно и ключ обязаны знать пояс"


def test_сводка_за_день_ждёт_отчёт_по_часам_владельца():
    src = (ROOT / "services" / "quiet_hours.py").read_text("utf-8")
    assert "morning_report_pending(pool, uid, now_utc)" in src
    assert "now_utc.hour < weekly_report.window_end_hour()" not in src, (
        "час окна по UTC отправлял сводку отдельным сообщением за час до отчёта")
