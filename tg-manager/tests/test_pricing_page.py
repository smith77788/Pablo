"""Публичная страница цен берёт цифры из источников тарифов, а не пишет их руками."""
from __future__ import annotations

from services import pricing_page, tiers


def test_prices_and_trial_come_from_their_sources(monkeypatch):
    monkeypatch.setenv("PRICE_TIER_PRO", "31")
    monkeypatch.setenv("TRIAL_DAYS", "7")
    f = pricing_page.facts()
    assert [p["key"] for p in f["plans"]] == list(tiers.TIERS)
    assert next(p for p in f["plans"] if p["key"] == "pro")["usd"] == 31
    page = pricing_page.render(f)
    assert "31 $" in page
    assert "Попробовать 7 дней бесплатно" in page
    assert "start=src-igcpricing" in page


def test_stars_price_shown_only_when_stars_are_sold(monkeypatch):
    f = {"plans": [{"key": "pro", "name": "Про", "emoji": "💎", "usd": 29, "stars": 3190,
                    "cap": "до 50 аккаунтов"}], "trial_days": 7, "discounts": {},
         "free": {}, "pay": "", "bot_url": "https://t.me/x?start=src-igcpricing"}
    assert "3 190 ⭐" in pricing_page.render(f)
    f["plans"][0]["stars"] = 0
    assert "⭐" not in pricing_page.render(f)


def test_no_trial_no_trial_promise():
    f = {"plans": [], "trial_days": 0, "discounts": {}, "free": {}, "pay": "",
         "bot_url": "https://t.me/x"}
    page = pricing_page.render(f)
    assert "бесплатно:" not in page and "Открыть бота" in page


def test_page_escapes_configured_text():
    f = {"plans": [{"key": "pro", "name": "<b>x</b>", "emoji": "", "usd": 1, "stars": 0,
                    "cap": "y"}], "trial_days": 0, "discounts": {}, "free": {},
         "pay": "<script>", "bot_url": "https://t.me/x"}
    page = pricing_page.render(f)
    assert "<script>" not in page and "&lt;b&gt;" in page
