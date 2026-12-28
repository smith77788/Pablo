"""Магазин и платный вход в сообщества — на USDT, звёзды выключены рубильником.

Решение владельца платформы (26.12.2026): оплаты звёздами в Infragram нет,
магазин «Услуги и поставщики» и платный вход в сообщества переводятся на USDT
(TRC-20) с самой быстрой оплатой: сумма до цента и адрес с кнопками
«скопировать», засчитывает автопроверка без нажатия «я оплатил».

Здесь — чистые части и связи; живая база — tests/test_usdt_checkout_postgres.py.
"""
from __future__ import annotations

import asyncio
import pathlib
from datetime import UTC, datetime, timedelta

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
WALLET = "TQn9Y2khEsLJW1ChVWFMSMeRDow5KcbLSE"
OWNER_WALLET = "TXYZopYRdj2D9XRtbG411XZZ3kM5VkAeBf"


@pytest.fixture(autouse=True)
def _no_stars(monkeypatch):
    monkeypatch.delenv("STARS_PAYMENTS_ENABLED", raising=False)


def test_stars_are_off_unless_the_platform_turns_them_on(monkeypatch):
    from services import stars_payments
    assert stars_payments.enabled() is False
    monkeypatch.setenv("STARS_PAYMENTS_ENABLED", "1")
    assert stars_payments.enabled() is True


def test_tron_addresses_are_checked():
    from services import usdt_checkout as U
    assert U.valid_wallet(WALLET) and U.valid_wallet(OWNER_WALLET)
    for bad in ("", "T123", "0x" + "a" * 40, WALLET[:-1], WALLET + "1", "TO" + WALLET[2:], None, 5):
        assert not U.valid_wallet(bad), bad


def test_payment_text_and_copy_buttons_carry_exact_amount_and_wallet():
    from services import usdt_checkout as U
    row = {"amount": 12.37, "wallet": WALLET, "status": "pending",
           "expires_at": datetime.now(UTC) + timedelta(hours=1)}
    html = U.instructions_html(row)
    assert "<code>12.37</code>" in html and f"<code>{WALLET}</code>" in html and "TRC-20" in html
    buttons = U.copy_buttons(row)[0]
    assert [b["copy_text"]["text"] for b in buttons] == ["12.37", WALLET]
    pub = U.public(row)
    assert pub["amount"] == "12.37" and pub["wallet"] == WALLET and pub["status"] == "pending"


def test_community_price_prefers_usdt_and_never_makes_paid_entry_free(monkeypatch):
    from services import community_core as c
    s = {"join_stars": 500, "renew_stars": 300, "join_usdt": 0, "renew_usdt": 0, "usdt_wallet": ""}
    # Цена только в звёздах, звёзды выключены: платить нечем, но вход остаётся платным —
    # заявку решает владелец, а не «вход стал бесплатным».
    assert c.price(s, "join") is None and c.paid(s, "join")
    monkeypatch.setenv("STARS_PAYMENTS_ENABLED", "1")
    assert c.price(s, "join") == {"stars": 500, "usdt": 0}
    s.update(join_usdt=7, renew_usdt=5, usdt_wallet=OWNER_WALLET)
    assert c.price(s, "join") == {"stars": 0, "usdt": 7}
    assert c.price(s, "renew") == {"stars": 0, "usdt": 5}
    monkeypatch.delenv("STARS_PAYMENTS_ENABLED")
    s["usdt_wallet"] = ""          # без кошелька USDT не выставить
    assert c.price(s, "join") is None
    free = {"join_stars": 0, "join_usdt": 0}
    assert not c.paid(free, "join") and c.price(free, "join") is None


def test_saving_usdt_price_needs_a_real_wallet():
    from services import community_core as c

    class _Pool:
        async def fetchrow(self, q, *a):
            return {"community_id": 1, "join_stars": 0, "renew_stars": 0, "join_usdt": 0,
                    "renew_usdt": 0, "usdt_wallet": "", "bot_id": None,
                    "label_founder": "А", "label_core": "Б", "label_node": "В", "label_mod": "Г"}

        async def execute(self, q, *a):
            return "UPDATE 1"

    with pytest.raises(ValueError, match="кошел"):
        asyncio.run(c.save_settings(_Pool(), 1, 1, {"join_usdt": 10}))
    with pytest.raises(ValueError, match="TRON"):
        asyncio.run(c.save_settings(_Pool(), 1, 1, {"join_usdt": 10, "usdt_wallet": "не адрес"}))


def test_market_refuses_new_stars_invoices_when_stars_are_off():
    from services import mp_shop as S
    from services import platform_switches, stars_payments
    platform_switches._OVERRIDE[S.SALES_SWITCH] = True
    try:
        with pytest.raises(PermissionError, match="звёзд"):
            asyncio.run(S.checkout(None, 1, [{"service_id": 1}], method="stars", stars_per_usd=60))
        assert stars_payments.OFF_TEXT
    finally:
        platform_switches._OVERRIDE.clear()


def test_market_usdt_needs_the_platform_wallet(monkeypatch):
    from services import mp_shop as S
    from services import platform_switches, usdt_checkout
    platform_switches._OVERRIDE[S.SALES_SWITCH] = True
    monkeypatch.setattr(usdt_checkout, "platform_wallet", lambda: "")
    try:
        with pytest.raises(PermissionError, match="USDT"):
            asyncio.run(S.checkout(None, 1, [{"service_id": 1}], method="usdt"))
    finally:
        platform_switches._OVERRIDE.clear()


def test_mini_app_offers_no_stars_rate_when_stars_are_off():
    from services import mini_app_mp_shop as M
    assert M._stars_per_usd() == 0


def test_checker_matches_shop_and_community_invoices_by_exact_amount():
    from services import payment_checker as pc
    now = datetime.now(UTC)
    rows = [
        {"id": 1, "kind": "mp", "ref": "abc", "buyer_id": 5, "wallet": WALLET, "amount": 12.37,
         "created_at": now - timedelta(minutes=5)},
        {"id": 2, "kind": "cb", "ref": "77", "buyer_id": 6, "wallet": WALLET, "amount": 12.38,
         "created_at": now - timedelta(minutes=5)},
    ]
    payments = [pc._checkout_as_payment(r) for r in rows]
    ts = int(now.timestamp() * 1000)
    transfers = [  # tronscan отдаёт новые первыми; старый перевод той же суммы — первым нарочно
        {"transaction_id": "old", "to_address": WALLET, "quant": "12370000",
         "block_ts": int((now - timedelta(days=1)).timestamp() * 1000),
         "tokenInfo": {"tokenId": pc._USDT_CONTRACT, "tokenDecimal": 6}},
        {"transaction_id": "tx1", "to_address": WALLET, "quant": "12370000", "block_ts": ts,
         "tokenInfo": {"tokenId": pc._USDT_CONTRACT, "tokenDecimal": 6}},
        {"transaction_id": "tx2", "to_address": WALLET, "quant": "12380000", "block_ts": ts,
         "tokenInfo": {"tokenId": pc._USDT_CONTRACT, "tokenDecimal": 6}},
    ]
    matches, ambiguous = pc.match_trc20(payments, transfers, WALLET, set())
    assert not ambiguous
    got = {p["_checkout"]["kind"]: tx for p, tx in matches}
    assert got == {"mp": "tx1", "cb": "tx2"}, "старый перевод из истории кошелька не засчитан"


def test_checker_confirms_checkouts_and_watches_owner_wallets(monkeypatch):
    """Перевод на кошелёк владельца сообщества засчитывается, а чужие переводы
    на его кошелёк не превращаются в тревогу админам."""
    from services import payment_checker as pc
    now = datetime.now(UTC)
    row = {"id": 9, "kind": "cb", "ref": "77", "buyer_id": 6, "wallet": OWNER_WALLET,
           "amount": 5.41, "created_at": now - timedelta(minutes=1)}
    fetched, confirmed, alerts = [], [], []

    async def fake_fetch(http, provider, url, **kw):
        fetched.append(kw["params"]["toAddress"])
        return {"token_transfers": [
            {"transaction_id": "txo", "to_address": OWNER_WALLET, "quant": "5410000",
             "block_ts": int(now.timestamp() * 1000),
             "tokenInfo": {"tokenId": pc._USDT_CONTRACT, "tokenDecimal": 6}},
            {"transaction_id": "noise", "to_address": OWNER_WALLET, "quant": "1000000",
             "block_ts": int(now.timestamp() * 1000),
             "tokenInfo": {"tokenId": pc._USDT_CONTRACT, "tokenDecimal": 6}}]}

    async def fake_confirm(pool, http, bot, r, tx):
        confirmed.append((r["id"], tx))

    async def fake_alert(*a, **kw):
        alerts.append(a)

    class _Pool:
        async def fetch(self, q, *a):
            return []

    monkeypatch.setattr(pc, "_fetch_json", fake_fetch)
    monkeypatch.setattr(pc, "_confirm_checkout", fake_confirm)
    monkeypatch.setattr(pc, "_alert_admins", fake_alert)
    monkeypatch.setattr(pc, "_TRON_WALLET", lambda: WALLET)
    asyncio.run(pc._check_trc20(_Pool(), None, None, [], [row]))
    assert fetched == [OWNER_WALLET], "кошелёк платформы без счетов не опрашиваем"
    assert confirmed == [(9, "txo")]
    assert alerts == []


def test_screens_offer_usdt_with_copy_buttons_and_no_stars_by_default():
    market = (ROOT / "mini_app/screens/mp_market.js").read_text(encoding="utf-8")
    assert "mpCartPay('usdt')" in market and "mpCopyPay('amount')" in market and "mpCopyPay('wallet')" in market
    assert "_mpWatchUsdt(" in market, "экран сам видит, что заказ оплачен"
    community = (ROOT / "mini_app/screens/community_core.js").read_text(encoding="utf-8")
    assert "cbcore-usdt_wallet" in community and "'join_usdt'" in community
    handler = (ROOT / "bot/handlers/community_core.py").read_text(encoding="utf-8")
    assert "CopyTextButton(" in handler and "core.usdt_pay_text(inv)" in handler
