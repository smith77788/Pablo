"""Реклама агента не выходит за месячный лимит владельца (50 $ с 01.01.2027).

services/ad_budget: без лимита реклама выключена, лимит общий на все каналы.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal

from services import ad_budget as ab


def test_cap_from_env_and_off_without_it(monkeypatch):
    monkeypatch.setenv(ab.ENV, "50")
    assert ab.monthly_cap() == Decimal(50)
    for bad in ("", "0", "-5", "пятьдесят"):
        monkeypatch.setenv(ab.ENV, bad)
        assert ab.monthly_cap() == 0


def test_spend_fits_only_inside_the_cap():
    cap = Decimal(50)
    assert ab.allowed(cap, Decimal("49.99"), Decimal("0.01"))
    assert not ab.allowed(cap, Decimal("49.99"), Decimal("0.02"))
    assert not ab.allowed(Decimal(0), Decimal(0), Decimal(1))      # лимита нет — нельзя
    assert not ab.allowed(cap, Decimal(0), Decimal(0))


def test_month_is_the_kyiv_calendar_month():
    # 31 декабря 23:30 UTC — уже 1 января по Киеву.
    assert ab.month_of(datetime(2026, 12, 31, 23, 30, tzinfo=timezone.utc)) == date(2027, 1, 1)


def test_report_line():
    assert "выключена" in ab.report_line(Decimal(0), Decimal(0))
    assert ab.report_line(Decimal(50), Decimal("12.50")) == "📣 Реклама в этом месяце: 12.50 $ из 50 $."
