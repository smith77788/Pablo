"""После первого результата человеку один раз предлагают поделиться ссылкой.

services/referral_offer: реферальная доля существовала, но о ней никто не знал.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from urllib.parse import parse_qs, urlsplit

from services import referral_offer as ro


def test_offer_names_the_real_share_and_the_link():
    text = ro.offer_text(20, "https://t.me/B?start=inv_ABC123")
    assert "20%" in text and "https://t.me/B?start=inv_ABC123" in text


def test_share_button_carries_the_link(monkeypatch):
    monkeypatch.setenv("TRIAL_DAYS", "7")
    q = parse_qs(urlsplit(ro.share_url("https://t.me/B?start=inv_ABC123")).query)
    assert q["url"] == ["https://t.me/B?start=inv_ABC123"] and "7 дней" in q["text"][0]
    monkeypatch.setenv("TRIAL_DAYS", "0")
    q = parse_qs(urlsplit(ro.share_url("https://t.me/B?start=inv_X")).query)
    assert "бесплатно" not in q["text"][0]


def test_nothing_at_night_or_without_a_share(monkeypatch):
    night = datetime(2027, 1, 5, 21, 0, tzinfo=timezone.utc)     # 23:00 по Киеву
    assert asyncio.run(ro.run_once(object(), object(), now=night)) == 0
    monkeypatch.setenv("REFERRAL_COMMISSION_PCT", "0")
    day = datetime(2027, 1, 5, 11, 0, tzinfo=timezone.utc)
    assert asyncio.run(ro.run_once(object(), object(), now=day)) == 0
