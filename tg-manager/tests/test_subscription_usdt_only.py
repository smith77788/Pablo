"""Подписку оплачивают только в USDT (решение владельца 26.12.2026).

Карта, TON и Stars убраны из оплаты подписки, но их код остаётся и включается
переменной SUB_PAY_METHODS. Здесь проверяется:
  • по умолчанию продаётся только USDT, опечатка в переменной не выключает оплату;
  • экран выбора способа показывает только USDT, даже если кошелёк TON, курс
    звезды и токен карты заданы;
  • кнопка выключенного способа (старое сообщение, подделанный callback) не
    создаёт счёт и не шлёт инвойс;
  • счёт в USDT выставляется по-прежнему и подтверждается переводом, вплоть до
    включения подписки (на настоящем Postgres);
  • счета Stars и карты, выставленные до выключения, по-прежнему проходят
    pre_checkout, а оформленное раньше автопродление Stars можно отключить.
"""
from __future__ import annotations

import asyncio
import datetime
import os
import time

import pytest
from bot.callbacks import SubCb

from tests.test_subscription_stars_and_ton_rate import _buttons, _Callback, _RecPool

_CARD = {"CARD_PROVIDER_TOKEN": "381764678:TEST:12345", "CARD_CURRENCY": "RUB",
         "CARD_PER_USD": "95"}


@pytest.fixture(autouse=True)
def _defaults(monkeypatch):
    """Состояние прода: переменная не задана, остальные способы настроены."""
    from bot.handlers import subscription as sh

    monkeypatch.delenv("SUB_PAY_METHODS", raising=False)
    for k in (*_CARD, "STARS_PER_USD"):
        monkeypatch.delenv(k, raising=False)
    sh.set_pay_config({**_CARD, "STARS_PER_USD": "77"})
    monkeypatch.setattr(sh, "_ton_wallet", lambda: "UQTONWALLET123")
    monkeypatch.setattr(sh, "_tron_wallet", lambda: "TWALLET123456")

    async def _rate(http=None):
        return 5.0

    monkeypatch.setattr(sh, "_live_ton_rate", _rate)
    yield
    for k in (*_CARD, "STARS_PER_USD"):
        sh._PAY_OVERRIDES.pop(k, None)


# ── какие способы включены ──────────────────────────────────────────────────

def test_only_usdt_is_sold_by_default():
    from services import sub_pay_methods as spm

    assert spm.methods() == ("USDT_TRC20",)
    assert spm.on("USDT_TRC20") and not spm.switched_off("USDT_TRC20")
    for cur in ("TON", "XTR", "XTR_SUB", "CARD"):
        assert not spm.on(cur) and spm.switched_off(cur), cur
    assert not spm.switched_off("BTC"), "неизвестная валюта — не «выключенный способ»"
    assert spm.label() == "USDT (TRC-20)"


@pytest.mark.parametrize("raw,expected", [
    ("", ("USDT_TRC20",)),
    ("мусор, BTC", ("USDT_TRC20",)),          # опечатка не выключает оплату
    ("usdt_trc20, ton", ("USDT_TRC20", "TON")),
    ("USDT_TRC20;stars;CARD", ("USDT_TRC20", "XTR", "CARD")),
    ("TON", ("TON",)),
])
def test_methods_come_back_through_the_variable(monkeypatch, raw, expected):
    from services import sub_pay_methods as spm

    monkeypatch.setenv("SUB_PAY_METHODS", raw)
    assert spm.methods() == expected


def test_stars_autorenew_follows_stars(monkeypatch):
    from services import sub_pay_methods as spm

    monkeypatch.setenv("SUB_PAY_METHODS", "USDT_TRC20,XTR")
    assert spm.on("XTR_SUB") and not spm.switched_off("XTR_SUB")


def test_handler_constants_match_the_switch():
    from bot.handlers import subscription as sh
    from services import sub_pay_methods as spm

    assert (spm.STARS, spm.STARS_SUB, spm.CARD) == (sh.STARS_CURRENCY, sh.STARS_SUB, sh.CARD)
    assert set(sh.ALLOWED_CURRENCIES) | {sh.CARD} == set(spm.KNOWN)


# ── экран выбора способа ────────────────────────────────────────────────────

async def test_period_screen_offers_only_usdt():
    from bot.handlers import subscription as sh

    cb = _Callback()
    await sh.cb_choose_period(
        cb, SubCb(action="choose_period", plan="paid", months=1, tier="pro"), _RecPool())
    texts = _buttons(cb.message.edits[-1][1])
    pay = [t for t in texts if "Назад" not in t]
    assert len(pay) == 1 and "USDT TRC-20" in pay[0], texts
    for gone in ("TON", "Stars", "⭐", "Картой"):
        assert not any(gone in t for t in pay), (gone, texts)


async def test_without_usdt_wallet_the_owner_sees_manual_request_not_other_methods(
        monkeypatch):
    from bot.handlers import subscription as sh

    monkeypatch.setattr(sh, "_tron_wallet", lambda: "")
    cb = _Callback()
    await sh.cb_choose_period(
        cb, SubCb(action="choose_period", plan="paid", months=1, tier="pro"), _RecPool())
    texts = _buttons(cb.message.edits[-1][1])
    assert not any(w in t for t in texts for w in ("TON", "Stars", "Картой")), texts
    assert "Автоматическая оплата не настроена" in cb.message.edits[-1][0]


# ── кнопки выключенных способов ─────────────────────────────────────────────

@pytest.mark.parametrize("currency", ["TON", "XTR", "XTR_SUB", "CARD"])
async def test_switched_off_button_creates_no_invoice(currency):
    from bot.handlers import subscription as sh

    cb = _Callback()
    cb.bot = None  # инвойс-ссылка Stars не должна запрашиваться вовсе
    pool = _RecPool()
    await sh.cb_pay(cb, SubCb(action="pay", plan="paid", months=1, currency=currency,
                              tier="pro"), pool)
    assert not [q for q, _ in pool.queries if "INSERT" in q], "счёт создан"
    assert cb.message.invoices == [], "инвойс отправлен"
    assert cb.answers and cb.answers[-1][1] is True
    assert "USDT" in cb.answers[-1][0] and "/subscription" in cb.answers[-1][0]
    assert len(cb.answers[-1][0]) <= 200, "Telegram обрезает alert длиннее 200 символов"


async def test_usdt_invoice_is_still_issued(monkeypatch):
    from bot.handlers import subscription as sh
    from services import usdt_invoice

    calls = []

    async def _create(pool, **kw):
        calls.append(kw)
        return kw["base_usdt"] + 0.37

    monkeypatch.setattr(usdt_invoice, "create_payment", _create)
    cb = _Callback()
    await sh.cb_pay(cb, SubCb(action="pay", plan="paid", months=1, currency="USDT_TRC20",
                              tier="pro"), _RecPool())
    assert len(calls) == 1
    kw = calls[0]
    assert kw["wallet"] == "TWALLET123456" and kw["tier"] == "pro" and kw["period_months"] == 1
    text = cb.message.edits[-1][0]
    assert f"{kw['base_usdt'] + 0.37:.2f} USDT" in text and "TRC-20" in text
    assert "TWALLET123456" in text


def test_busy_amounts_do_not_send_people_to_ton():
    from services import usdt_invoice

    msg = str(usdt_invoice.NoFreeAmountError())
    assert "TON" not in msg and "USDT" in msg


# ── экраны подписки и настройки оплаты ──────────────────────────────────────

async def _menu(monkeypatch, stars_row):
    from bot.handlers import subscription as sh
    from services import free_quota

    async def _expiry(pool, uid):
        return "free", None

    async def _stars(pool, uid):
        return stars_row

    monkeypatch.setattr(sh, "_get_plan_expiry", _expiry)
    monkeypatch.setattr(sh, "active_stars_subscription", _stars)
    monkeypatch.setattr(free_quota, "monthly_limit", lambda: 0)
    return await sh._build_menu_text_and_kb(_RecPool(), 555)


async def test_menu_lists_only_usdt_and_hides_stars_autorenew(monkeypatch):
    text, kb = await _menu(monkeypatch, None)
    assert "Оплата: USDT ✅" in text
    for gone in ("TON ✅", "TON ❌", "Stars ✅", "Stars ❌", "Карта"):
        assert gone not in text, gone
    texts = [b.text for row in kb.inline_keyboard for b in row]
    assert not any("Автопродление Stars" in t for t in texts), texts


async def test_existing_stars_autorenew_can_still_be_switched_off(monkeypatch):
    _, kb = await _menu(monkeypatch, {"reference": "PAY-OLD001", "tx_hash": "c", "tier": "pro"})
    texts = [b.text for row in kb.inline_keyboard for b in row]
    assert any("Автопродление Stars" in t for t in texts), (
        "у оформившего раньше автопродление пропала кнопка его отключения")


def test_payment_settings_say_what_is_sold():
    from bot.handlers import subscription as sh

    text = sh._payment_settings_text()
    assert "Подписку сейчас оплачивают: <b>USDT (TRC-20)</b>" in text
    assert "Выключены для подписки: TON, Telegram Stars, карта" in text


# ── счета, выставленные до выключения ───────────────────────────────────────

def test_open_stars_and_card_invoices_still_pass_precheckout():
    from bot.handlers import subscription as sh

    later = datetime.datetime.now(datetime.UTC) + datetime.timedelta(hours=3)
    stars = {"status": "pending", "expires_at": later, "amount_crypto": 2233,
             "currency": "XTR"}
    card = {"status": "pending", "expires_at": later, "amount_crypto": 280000,
            "currency": "RUB"}
    assert sh.precheckout_verdict(stars, 2233, "XTR") is None
    assert sh.precheckout_verdict(card, 280000, "RUB") is None


# ── USDT от кнопки до включённой подписки, настоящий Postgres ───────────────

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
UID = 99_000_977
WALLET = "TUSDTONLYWALLET00000000000000000"


def test_usdt_button_to_active_subscription_on_real_schema(monkeypatch):
    if not DSN:
        pytest.skip("нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")
    import asyncpg
    from bot.handlers import subscription as sh
    from services import payment_checker as pc

    monkeypatch.setattr(sh, "_tron_wallet", lambda: WALLET)

    async def clean(pool):
        await pool.execute("DELETE FROM payments WHERE user_id=$1", UID)
        await pool.execute("DELETE FROM subscriptions WHERE user_id=$1", UID)

    async def go():
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=3)
        try:
            await clean(pool)
            refused = _Callback()
            refused.from_user.id = UID
            await sh.cb_pay(refused, SubCb(action="pay", plan="paid", months=1,
                                           currency="TON", tier="pro"), pool)
            after_refusal = await pool.fetchval(
                "SELECT count(*) FROM payments WHERE user_id=$1", UID)

            cb = _Callback()
            cb.from_user.id = UID
            await sh.cb_pay(cb, SubCb(action="pay", plan="paid", months=1,
                                      currency="USDT_TRC20", tier="pro"), pool)
            pay = await pool.fetchrow(
                "SELECT * FROM payments WHERE user_id=$1 AND status='pending'", UID)
            transfer = {
                "transaction_id": "TXUSDTONLY1",
                "to_address": WALLET,
                "quant": str(round(float(pay["amount_crypto"]) * 1_000_000)),
                "tokenInfo": {"tokenId": pc._USDT_CONTRACT, "tokenDecimal": 6},
                "confirmed": True,
                "block_ts": int(time.time() * 1000) + 60_000,
            }
            matches, ambiguous = pc.match_trc20([dict(pay)], [transfer], WALLET, set())
            for payment, txid in matches:
                await pc._confirm(pool, None, payment, txid)
            status = await pool.fetchval(
                "SELECT status FROM payments WHERE id=$1", pay["id"])
            sub = await pool.fetchrow(
                "SELECT tier, expires_at > now() AS live FROM subscriptions "
                "WHERE user_id=$1 AND is_active", UID)
            return after_refusal, pay, matches, ambiguous, status, sub
        finally:
            await clean(pool)
            await pool.close()

    after_refusal, pay, matches, ambiguous, status, sub = \
        asyncio.new_event_loop().run_until_complete(go())
    assert after_refusal == 0, "кнопка TON создала счёт"
    assert pay is not None and pay["currency"] == "USDT_TRC20" and pay["tier"] == "pro"
    assert len(matches) == 1 and not ambiguous
    assert status == "confirmed"
    assert sub is not None and sub["live"] and sub["tier"] == "pro"
