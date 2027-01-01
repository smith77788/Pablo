"""Конец пробного периода говорит цену и скидку, а не про прогрев аккаунтов.

Продавец с ботом получал в конце триала текст про «прогрев аккаунтов», которого у
него нет, и ни слова о цене: шаг «пробный период → оплата» терял людей молча.
services/subscription_notices.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

from services import subscription_notices as sn

NOW = datetime(2027, 1, 5, 12, 0, tzinfo=timezone.utc)


def test_trial_texts_carry_prices_and_discounts(monkeypatch):
    from config import PERIOD_DISCOUNTS
    from services import tiers
    monkeypatch.setenv("PRICE_TIER_PRO", "31")
    soon = sn.trial_expiring_text(NOW + timedelta(days=2), NOW)
    gone = sn.trial_expired_text(NOW - timedelta(hours=1))
    for text in (soon, gone):
        assert "Пробный период" in text and "прогрев" not in text
        assert "31 $" in text and f"{tiers.price_usd('business')} $" in text
        assert f"−{PERIOD_DISCOUNTS[12]}%" in text
    assert "через 2 дн." in soon


class _Pool:
    def __init__(self, rows):
        self.rows = rows

    async def fetch(self, *_a):
        return self.rows


def test_trial_users_are_the_ones_who_never_paid_after_the_trial():
    assert asyncio.run(sn._trial_users(_Pool([{"owner_id": 5}, {"owner_id": 7}]))) == {5, 7}


def test_a_broken_read_falls_back_to_the_old_texts():
    class _Broken:
        async def fetch(self, *_a):
            raise RuntimeError("нет базы")
    assert asyncio.run(sn._trial_users(_Broken())) == set()
    # Строки без нужной колонки (чужая заглушка) — тоже не падаем.
    assert asyncio.run(sn._trial_users(_Pool([{"user_id": 1}]))) == set()
