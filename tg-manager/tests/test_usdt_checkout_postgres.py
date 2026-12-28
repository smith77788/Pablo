"""USDT в магазине и на платном входе в сообщество — на ЖИВОЙ базе, вся цепочка.

Счёт → уникальная сумма на кошельке → перевод в tronscan (подменён) →
автопроверка payment_checker → заказ оплачен и выдан со склада / человек
получил место в сообществе. Повтор того же перевода ничего не выдаёт второй раз.
"""
from __future__ import annotations

from datetime import UTC, datetime

import pytest

from tests.test_community_builder_deploy_postgres import (  # noqa: F401 — фикстуры
    OWNER, _run, community, pool,
)

PLATFORM = "TQn9Y2khEsLJW1ChVWFMSMeRDow5KcbLSE"
OWNER_WALLET = "TXYZopYRdj2D9XRtbG411XZZ3kM5VkAeBf"
SHOP_OWNER, BUYER = 990771, 990772
JOINER = 990773
BOT = 5550002


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    from services import usdt_checkout
    monkeypatch.delenv("STARS_PAYMENTS_ENABLED", raising=False)
    monkeypatch.setenv("MP_SHOP_SALES_ENABLED", "1")
    monkeypatch.setattr(usdt_checkout, "platform_wallet", lambda: PLATFORM)


def _transfer(txid, amount, to):
    from services import payment_checker as pc
    return {"transaction_id": txid, "to_address": to, "quant": str(int(round(float(amount) * 1_000_000))),
            "block_ts": int(datetime.now(UTC).timestamp() * 1000) + 1000,
            "tokenInfo": {"tokenId": pc._USDT_CONTRACT, "tokenDecimal": 6}}


def _settle(pool, monkeypatch, transfers_by_wallet, sent):
    """Один проход автопроверки по открытым счетам с подменённым tronscan."""
    from services import payment_checker as pc
    from services import usdt_checkout

    async def fake_fetch(http, provider, url, **kw):
        return {"token_transfers": transfers_by_wallet.get(kw["params"]["toAddress"], [])}

    async def no_alert(*a, **kw):
        return None

    monkeypatch.setattr(pc, "_fetch_json", fake_fetch)
    monkeypatch.setattr(pc, "_alert_admins", no_alert)
    monkeypatch.setattr(pc, "_TRON_WALLET", lambda: PLATFORM)

    async def go():
        rows = await usdt_checkout.open_rows(pool)
        await pc._check_trc20(pool, None, _Bot(sent), [], rows)
    _run(go())


class _Bot:
    def __init__(self, sent):
        self.sent = sent

    async def send_message(self, chat_id, text, **kw):
        self.sent.append((chat_id, text))


async def _clean_shop(pool):
    pids = [r["id"] for r in await pool.fetch("SELECT id FROM mp_providers WHERE owner_id=$1", SHOP_OWNER)]
    if pids:
        refs = [r["checkout_ref"] for r in await pool.fetch(
            "SELECT checkout_ref FROM mp_orders WHERE provider_id = ANY($1::bigint[])", pids)]
        await pool.execute("DELETE FROM usdt_checkouts WHERE kind='mp' AND ref = ANY($1::text[])", refs)
        await pool.execute("DELETE FROM mp_orders WHERE provider_id = ANY($1::bigint[])", pids)
        await pool.execute("DELETE FROM mp_providers WHERE id = ANY($1::bigint[])", pids)


def test_shop_order_paid_in_usdt_is_delivered_once(pool, monkeypatch):  # noqa: F811
    from services import mp_shop as S
    from services import provider_marketplace as mp

    async def setup():
        await _clean_shop(pool)
        prov = await mp.register_provider(pool, SHOP_OWNER, "USDT Shop", category="content")
        await mp.set_provider_status(pool, prov["id"], "verified", by=1)
        sid = (await mp.create_service(pool, prov["id"], title="Ключ", price_cents=500,
                                       min_qty=1, max_qty=5))["id"]
        await S.set_delivery_mode(pool, sid, prov["id"], "auto")
        await S.add_stock(pool, sid, prov["id"], "key-1\nkey-2\nkey-3")
        return sid
    sid = _run(setup())

    res = _run(S.checkout(pool, BUYER, [{"service_id": sid, "qty": 1}], method="usdt"))
    order = res["orders"][0]
    assert order["pay_method"] == "usdt" and order["status"] == "awaiting_payment"
    amount = float(res["usdt"]["amount"])
    assert res["usdt"]["wallet"] == PLATFORM
    base = order["total_cents"] / 100
    assert base < amount < base + 1, "сумма — цена плюс уникальные центы"
    second = _run(S.checkout(pool, BUYER, [{"service_id": sid, "qty": 1}], method="usdt"))
    assert second["usdt"]["amount"] != res["usdt"]["amount"], "два открытых счёта не делят сумму"

    view = _run(S.get_order(pool, order["id"], BUYER))
    assert view["usdt"]["amount"] == res["usdt"]["amount"], "покупатель видит, сколько и куда платить"

    sent: list = []
    # Не та сумма (без центов) не засчитывается; точная — засчитывается.
    _settle(pool, monkeypatch, {PLATFORM: [_transfer("tx-wrong", base, PLATFORM)]}, sent)
    assert _run(S.get_order(pool, order["id"], BUYER))["status"] == "awaiting_payment"
    _settle(pool, monkeypatch, {PLATFORM: [_transfer("tx-shop", amount, PLATFORM)]}, sent)
    paid = _run(S.get_order(pool, order["id"], BUYER))
    assert paid["status"] == "delivered" and len(paid["items"]) == 1
    assert any(uid == BUYER for uid, _ in sent), "покупателю сообщили"
    # Повтор того же перевода ничего не выдаёт второй раз.
    _settle(pool, monkeypatch, {PLATFORM: [_transfer("tx-shop", amount, PLATFORM)]}, sent)
    assert _run(pool.fetchval("SELECT COUNT(*) FROM mp_stock_items WHERE service_id=$1 AND status='sold'",
                              sid)) == 1
    _run(_clean_shop(pool))


def test_community_entry_paid_in_usdt_lets_the_person_in(pool, community, monkeypatch):  # noqa: F811
    from services import community_core as c

    cid = community["id"]
    _run(pool.execute("DELETE FROM managed_bots WHERE bot_id=$1", BOT))
    _run(pool.execute("INSERT INTO managed_bots(token, bot_id, username, added_by) VALUES('t:usdt',$1,'club',$2)",
                      BOT, OWNER))
    with pytest.raises(ValueError):
        _run(c.save_settings(pool, OWNER, cid, {"join_usdt": 9}))   # без кошелька нельзя
    _run(c.save_settings(pool, OWNER, cid, {"founder_limit": 5, "join_usdt": 9, "renew_usdt": 4,
                                            "usdt_wallet": OWNER_WALLET, "bot_id": BOT}))
    s = _run(c.get_settings(pool, cid))
    inv = _run(c.open_invoice(pool, None, s, JOINER, "Клуб"))
    assert inv and inv["usdt"]["wallet"] == OWNER_WALLET and inv["kind"] == "founder"
    amount = float(inv["usdt"]["amount"])
    assert 9 < amount < 10
    again = _run(c.open_invoice(pool, None, _run(c.get_settings(pool, cid)), JOINER, "Клуб"))
    assert again["usdt"]["amount"] == inv["usdt"]["amount"] and again["id"] == inv["id"], \
        "повторная заявка — тот же счёт и та же сумма"

    let_in: list = []

    async def fake_after(pool_, http, token, res):
        let_in.append(res)
    monkeypatch.setattr(c, "after_payment", fake_after)

    _settle(pool, monkeypatch, {OWNER_WALLET: [_transfer("tx-club", amount, OWNER_WALLET)]}, [])
    assert let_in and let_in[0]["tg_user_id"] == JOINER and let_in[0]["seat_no"]
    charge = _run(pool.fetchrow("SELECT * FROM cb_core_charges WHERE charge_id='usdt:tx-club'"))
    assert charge["usdt_cents"] == round(amount * 100) and charge["stars"] == 0
    _settle(pool, monkeypatch, {OWNER_WALLET: [_transfer("tx-club", amount, OWNER_WALLET)]}, [])
    assert len(let_in) == 1, "тот же перевод не впускает второй раз"
    stats = _run(c.overview(pool, OWNER, cid))["stats"]
    assert stats["usdt_cents_total"] == round(amount * 100)
    _run(pool.execute("DELETE FROM usdt_checkouts WHERE kind='cb' AND buyer_id=$1", JOINER))
    _run(pool.execute("DELETE FROM managed_bots WHERE bot_id=$1", BOT))


def test_stars_only_price_with_stars_off_leaves_the_request_to_the_owner(pool, community):  # noqa: F811
    from services import community_core as c

    cid = community["id"]
    _run(pool.execute("DELETE FROM managed_bots WHERE bot_id=$1", BOT))
    _run(pool.execute("INSERT INTO managed_bots(token, bot_id, username, added_by) VALUES('t:usdt',$1,'club',$2)",
                      BOT, OWNER))
    _run(c.save_settings(pool, OWNER, cid, {"join_stars": 100, "bot_id": BOT}))
    s = _run(c.get_settings(pool, cid))
    assert c.paid(s, "join"), "вход остаётся платным"
    assert _run(c.open_invoice(pool, None, s, JOINER, "Клуб")) is None, "счёт в звёздах не выставляется"
    _run(pool.execute("DELETE FROM managed_bots WHERE bot_id=$1", BOT))
