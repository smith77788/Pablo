"""Анти-фрод рефералки (services/referral_guard): отсечение свежих аккаунтов.

Чистые тесты — порог возраста аккаунта по user_id. Без БД и сети.
"""
from __future__ import annotations

from datetime import datetime, timezone

from services import referral_guard as rg

# Старый аккаунт: маленький id ≈ 2013 год (из опорных точек tg_userid_date).
_OLD = 1_000_000
_NOW = datetime(2026, 12, 15, tzinfo=timezone.utc)


def test_old_account_not_fresh_at_default_threshold():
    assert rg.is_fresh_account(_OLD, now=_NOW, min_days=30) is False
    assert rg.bonus_allowed(_OLD, now=_NOW, min_days=30) is True


def test_threshold_disabled_never_fresh():
    # min_days=0 → проверка выключена, прежнее поведение
    assert rg.is_fresh_account(_OLD, now=_NOW, min_days=0) is False


def test_huge_threshold_makes_even_old_account_fresh():
    # Возраст старого аккаунта — тысячи дней; порог выше него → «свежий».
    age = rg.account_age_days(_OLD, now=_NOW)
    assert age is not None and age > 3000
    assert rg.is_fresh_account(_OLD, now=_NOW, min_days=int(age) + 1000) is True
    assert rg.bonus_allowed(_OLD, now=_NOW, min_days=int(age) + 1000) is False


def test_account_age_grows_with_id():
    # Больший id — моложе аккаунт (меньше дней).
    old = rg.account_age_days(1_000_000, now=_NOW)
    new = rg.account_age_days(7_000_000_000, now=_NOW)
    assert old is not None and new is not None
    assert old > new >= 0


def test_min_account_age_days_default(monkeypatch):
    monkeypatch.delenv("REFERRAL_MIN_ACCOUNT_AGE_DAYS", raising=False)
    assert rg.min_account_age_days() == 30
    monkeypatch.setenv("REFERRAL_MIN_ACCOUNT_AGE_DAYS", "7")
    assert rg.min_account_age_days() == 7
    monkeypatch.setenv("REFERRAL_MIN_ACCOUNT_AGE_DAYS", "0")
    assert rg.min_account_age_days() == 0
    monkeypatch.setenv("REFERRAL_MIN_ACCOUNT_AGE_DAYS", "мусор")
    assert rg.min_account_age_days() == 30
