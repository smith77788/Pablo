"""Менеджер продаж администратора продаёт подписку Infragram и видно, откуда пришёл клиент.

До этого ссылка оплаты тарифа (/start pay_<тариф>_<N>m) не несла метки, а менеджер
продаж не умел дать кнопку оплаты подписки: владелец не знал, какой пост или
разговор принёс деньги. services/platform_acquisition.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from services import platform_acquisition as pacq


def _tier_products():
    return [{**row, "id": i + 1, "in_stock": True, "is_active": True}
            for i, row in enumerate(pacq.tier_product_rows())]


# ── метка в /start ────────────────────────────────────────────────────────────

@pytest.mark.parametrize("param, expected", [
    ("src-igp12", ("", "p12")),
    ("pay_pro_3m-igd7", ("pay_pro_3m", "d7")),
    ("pay_business_1m-igcJan27", ("pay_business_1m", "cJan27")),
    ("pay_pro_3m", ("pay_pro_3m", None)),
    ("", ("", None)),
])
def test_our_start_params_lose_only_the_source_tail(param, expected):
    assert pacq.split_source(param) == expected


@pytest.mark.parametrize("param", [
    "inv_abc-igp12",        # чужой параметр: хвост не наш
    "s-shop-igp1",          # витрина продавца
    "ws_x-igp1",
    "src-igx12",            # неизвестный вид источника
    "src-igp",              # без id
    "pay_pro_1m-igd1!",     # недопустимый знак
])
def test_foreign_or_broken_params_stay_untouched(param):
    assert pacq.split_source(param) == (param, None)


def test_checkout_param_stays_within_the_telegram_limit():
    assert pacq.checkout_param("pro", 3, "d42") == "pay_pro_3m-igd42"
    long_src = "c" + "A" * 24
    p = pacq.checkout_param("business", 12, long_src)
    assert len(p) <= pacq.START_PARAM_MAX
    # Каждая ссылка возвращается к разбору в главном боте.
    assert pacq.split_source(pacq.checkout_param("pro", 1, "d9")) == ("pay_pro_1m", "d9")


def test_start_link_carries_the_post():
    link = pacq.start_link("@MyBot", pacq.post_source(5))
    assert link == "https://t.me/MyBot?start=src-igp5"
    with pytest.raises(ValueError):
        pacq.start_link("MyBot", "zz")


# ── кнопки оплаты под ответом менеджера ───────────────────────────────────────

def test_button_appears_only_for_the_tier_the_manager_named():
    products = _tier_products()
    btns = pacq.pay_buttons(products, "что посоветуете?",
                            "Вам подойдёт Infragram Про: до 50 аккаунтов.",
                            bot_username="MyBot", source="d3")
    assert len(btns) == 1
    assert "Про" in btns[0]["text"]
    assert btns[0]["url"] == "https://t.me/MyBot?start=pay_pro_1m-igd3"


def test_no_button_without_a_named_tier_or_bot():
    products = _tier_products()
    assert pacq.pay_buttons(products, "привет", "Здравствуйте! Чем помочь?",
                            bot_username="MyBot") == []
    assert pacq.pay_buttons(products, "", "Infragram Про", bot_username="") == []


def test_ordinary_products_never_get_a_subscription_button():
    products = [{"name": "Infragram Про", "sku": "x", "attributes": {}, "in_stock": True}]
    assert pacq.pay_buttons(products, "", "Infragram Про", bot_username="MyBot") == []


def test_hidden_or_out_of_stock_tier_gets_no_button():
    products = _tier_products()
    for p in products:
        p["is_active"] = False
    assert pacq.pay_buttons(products, "", "Infragram Про", bot_username="MyBot") == []


def test_tier_rows_use_current_subscription_prices(monkeypatch):
    from services import tiers
    monkeypatch.setenv("PRICE_TIER_PRO", "33")
    rows = {r["attributes"][pacq.TIER_ATTR]: r for r in pacq.tier_product_rows()}
    assert set(rows) == set(tiers.TIERS)
    assert rows["pro"]["price_cents"] == 3300
    btn = pacq.pay_buttons([{**rows["pro"], "in_stock": True}], "", "Infragram Про",
                           bot_username="B")[0]
    assert "33 $" in btn["text"]


def test_json_attributes_from_the_database_are_read():
    p = {"name": "Infragram Бизнес", "attributes": '{"infragram_tier": "business", '
                                                   '"infragram_months": 12}'}
    assert pacq.tier_of_product(p) == ("business", 12)
    p["attributes"] = '{"infragram_tier": "business", "infragram_months": 5}'
    assert pacq.tier_of_product(p) == ("business", 1)      # срока 5 мес. нет


# ── только администратор платформы ───────────────────────────────────────────

def test_only_the_platform_admin_sells_infragram(monkeypatch):
    monkeypatch.setenv("ADMIN_IDS", "111, 222")
    assert pacq.is_platform_owner(111)
    assert not pacq.is_platform_owner(333)
    assert not pacq.is_platform_owner(None)
    monkeypatch.setenv("ADMIN_IDS", "")
    assert not pacq.is_platform_owner(111)


def test_a_customers_manager_shows_no_infragram_buttons(monkeypatch):
    from services import bot_sales_persona as bsp
    monkeypatch.setenv("ADMIN_IDS", "111")
    monkeypatch.setenv("BOT_USERNAME", "MainBot")
    products = _tier_products()
    reply = "Берите Infragram Старт."
    theirs = asyncio.run(bsp._platform_pay_buttons(999, products, "", reply, {"id": 4}))
    ours = asyncio.run(bsp._platform_pay_buttons(111, products, "", reply, {"id": 4}))
    assert theirs == []
    assert ours and ours[0]["url"] == "https://t.me/MainBot?start=pay_start_1m-igd4"


def test_ensure_tier_products_refuses_a_non_admin(monkeypatch):
    monkeypatch.setenv("ADMIN_IDS", "111")
    with pytest.raises(PermissionError):
        asyncio.run(pacq.ensure_tier_products(object(), 1, 999))


# ── воронка: какой источник принёс оплату ─────────────────────────────────────

def test_payment_goes_to_the_last_touch_within_the_window():
    t0 = datetime(2027, 1, 1, tzinfo=timezone.utc)
    touches = [
        {"user_id": 1, "kind": "start", "source": "p10", "created_at": t0},
        {"user_id": 1, "kind": "checkout", "source": "d5", "created_at": t0 + timedelta(hours=2)},
        {"user_id": 2, "kind": "start", "source": "p10", "created_at": t0},
        {"user_id": 3, "kind": "start", "source": "p11", "created_at": t0 - timedelta(days=60)},
    ]
    payments = [
        {"user_id": 1, "amount_usd": 29, "confirmed_at": t0 + timedelta(hours=3)},
        {"user_id": 3, "amount_usd": 15, "confirmed_at": t0 + timedelta(hours=1)},
    ]
    out = pacq.summarize(touches, payments)
    rows = {r["source"]: r for r in out["rows"]}
    assert rows["d5"]["paid"] == 1 and rows["d5"]["revenue_usd"] == 29
    assert rows["p10"]["started"] == 2 and rows["p10"]["paid"] == 0
    # Касание 60-дневной давности — уже не источник оплаты.
    assert rows["-"]["paid"] == 1 and rows["-"]["revenue_usd"] == 15
    assert out["paid_usd"] == 44 and out["paid_people"] == 2
    assert rows["d5"]["kind"] == "менеджер продаж" and rows["p10"]["kind"] == "пост"


def test_people_not_clicks_are_counted():
    t0 = datetime(2027, 1, 1, tzinfo=timezone.utc)
    touches = [{"user_id": 7, "kind": "checkout", "source": "d1",
                "created_at": t0 + timedelta(minutes=i)} for i in range(5)]
    out = pacq.summarize(touches, [])
    assert out["rows"][0]["checkout"] == 1
