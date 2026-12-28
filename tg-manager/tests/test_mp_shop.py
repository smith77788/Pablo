"""Магазин «Услуги и поставщики»: заказ, оплата звёздами, автовыдача, споры, выплаты.

Чистые проверки (деньги, склад, payload счёта, права на действия, рубильники)
идут везде. Полный путь покупки — на живом Postgres (INFRAGRAM_TEST_DSN): резерв
склада под `FOR UPDATE SKIP LOCKED`, повторная доставка оплаты, окно спора и
баланс поставщика зависят от настоящей базы, заглушка пула их не проверит.
"""
from __future__ import annotations

import asyncio
import os
import pathlib
import re
from datetime import UTC, datetime, timedelta

import pytest

from services import mp_shop as S
from services import platform_switches

ROOT = pathlib.Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def _switches(monkeypatch):
    platform_switches._OVERRIDE.clear()
    monkeypatch.setitem(platform_switches._STATE, "pool", None)
    monkeypatch.delenv(S.SALES_SWITCH, raising=False)
    monkeypatch.delenv(S.PAYOUTS_SWITCH, raising=False)
    # Наборы ниже проверяют поток оплаты звёздами: он сохранён за рубильником
    # (services/stars_payments.py), по умолчанию выключенным. USDT — отдельно,
    # tests/test_usdt_checkout*.py.
    monkeypatch.setenv("STARS_PAYMENTS_ENABLED", "1")
    yield
    platform_switches._OVERRIDE.clear()


# ── Чистые ───────────────────────────────────────────────────────────────────
def test_stock_lines_drop_blanks_and_repeats():
    assert S.parse_stock_lines("a\n\n b \na\r\nc") == ["a", "b", "c"]
    assert S.parse_stock_lines("") == []
    with pytest.raises(ValueError):
        S.parse_stock_lines("x" * (S.STOCK_LINE_MAX + 1))
    with pytest.raises(ValueError):
        S.parse_stock_lines("\n".join(str(i) for i in range(S.STOCK_UPLOAD_MAX + 1)))


def test_order_money_is_integer_and_commission_on_top():
    r = S.order_split(150, 2, 1000)
    assert r["provider_cents"] == 300 and r["platform_cents"] == 30 and r["final_cents"] == 330
    with pytest.raises(ValueError):
        S.order_split(150, 0, 1000)


def test_stars_round_up_and_zero_rate_means_off():
    assert S.stars_for(330, 60) == 198
    assert S.stars_for(1, 60) == 1          # 0.6 звезды → 1, не бесплатно
    assert S.stars_for(330, 0) == 0
    assert S.stars_for(0, 60) == 0


def test_invoice_payload_never_matches_subscription_invoices():
    from bot.handlers.subscription import _STARS_PAYLOAD_RE
    ref = S.gen_ref()
    payload = S.make_payload(ref)
    assert S.parse_payload(payload) == ref
    assert not _STARS_PAYLOAD_RE.match(payload)
    assert S.parse_payload("5:pro:1:PAY-ABC123") is None
    assert S.parse_payload("mpc:MP-short") is None


def test_precheck_refuses_foreign_wrong_sum_closed_and_expired():
    now = datetime.now(UTC)
    o = {"buyer_id": 7, "pay_method": "stars", "status": "awaiting_payment",
         "expires_at": now + timedelta(minutes=5), "pay_amount": 100}
    two = [o, {**o, "pay_amount": 50}]
    assert S.precheck_verdict([o], 7, 100, "XTR", now) is None
    assert S.precheck_verdict(two, 7, 150, "XTR", now) is None   # корзина — одной суммой
    assert S.precheck_verdict(two, 7, 100, "XTR", now)           # оплатили не всю корзину
    assert S.precheck_verdict([o], 8, 100, "XTR", now)           # чужой заказ
    assert S.precheck_verdict([o], 7, 99, "XTR", now)            # сумма
    assert S.precheck_verdict([o], 7, 100, "USD", now)           # валюта
    assert S.precheck_verdict([{**o, "status": "paid"}], 7, 100, "XTR", now)
    assert S.precheck_verdict([o, {**o, "expires_at": now - timedelta(seconds=1)}], 7, 200, "XTR", now)
    assert S.precheck_verdict([], 7, 100, "XTR", now)


def test_buyer_fields_are_checked_and_only_declared_ones_kept():
    schema = [{"name": "Ссылка на канал"}, {"name": "Пожелания", "required": False}, "Ссылка на канал", 5]
    assert S.norm_fields(schema) == [{"name": "Ссылка на канал", "required": True},
                                     {"name": "Пожелания", "required": False}]
    with pytest.raises(ValueError):
        S.check_params(schema, {"Пожелания": "x"})
    assert S.check_params(schema, {"Ссылка на канал": " t.me/a ", "лишнее": "y"}) == {
        "Ссылка на канал": "t.me/a"}


def test_each_side_does_only_its_own_steps():
    assert S.action_allowed("deliver", "provider", "paid") is None
    assert S.action_allowed("deliver", "buyer", "paid")          # покупатель не выдаёт сам себе
    assert S.action_allowed("confirm", "provider", "delivered")  # поставщик не подтверждает за покупателя
    assert S.action_allowed("refund", "provider", "disputed")    # возврат решает площадка
    assert S.action_allowed("confirm", "admin", "delivered")     # и площадка не жмёт за покупателя
    assert S.action_allowed("release", "admin", "disputed") is None
    assert S.action_allowed("dispute", "buyer", "completed")     # после завершения спора нет


def test_delivery_text_escapes_what_the_supplier_uploaded():
    t = S.delivery_text({"id": 3, "title": "<b>x</b>"}, ["a<script>", "k&2"])
    assert "<script>" not in t and "&lt;script&gt;" in t and "k&amp;2" in t


def test_money_switches_are_off_by_default_and_live_in_the_shop_not_crm():
    assert not S.sales_enabled() and not S.payouts_enabled()
    crm = {v["key"] for v in platform_switches.view()}
    shop = {v["key"] for v in platform_switches.view(shop=True)}
    assert shop == {"mp_sales", "mp_payouts"} and not crm & shop


def test_stars_order_is_refused_while_sales_are_off():
    with pytest.raises(PermissionError):
        asyncio.run(S.create_order(None, 1, 1, stars_per_usd=60))
    with pytest.raises(PermissionError):    # и балансом магазина тоже
        asyncio.run(S.create_order(None, 1, 1, method="credit"))
    with pytest.raises(PermissionError):    # тест без денег — только админу
        asyncio.run(S.create_order(None, 1, 1, method="test"))


def test_payout_request_is_refused_while_payouts_are_off():
    with pytest.raises(PermissionError):
        asyncio.run(S.request_payout(None, 1, 100, method="usdt_trc20", wallet="T" * 34))


def test_the_bot_checks_the_order_and_the_switch_before_taking_stars():
    src = (ROOT / "bot/handlers/mp_shop_pay.py").read_text(encoding="utf-8")
    pre = src[src.index("async def on_mp_pre_checkout"):src.index("async def on_mp_paid")]
    assert "precheck_verdict(" in pre and "sales_enabled()" in pre
    assert "ok=False" in pre
    main = (ROOT / "main.py").read_text(encoding="utf-8")
    assert "mp_shop_pay_handler.router" in main


def test_admin_routes_are_admin_only_and_screen_asks_before_money_steps():
    src = (ROOT / "services/mini_app_mp_shop.py").read_text(encoding="utf-8")
    for fn in ("admin_shop", "admin_shop_set", "admin_payout"):
        start = src.index(f"async def {fn}(")
        end = src.find("\n    async def ", start + 1)
        body = src[start:end if end > 0 else len(src)]
        assert "if not _is_admin(uid):\n            return await deny_admin(" in body, fn
    js = (ROOT / "mini_app/screens/mp_market.js").read_text(encoding="utf-8")
    for fn, call in (("mpAdmSwitch", "/api/miniapp/mp/admin/shop"),
                     ("mpAdmPayout", "/api/miniapp/mp/admin/payout/")):
        body = js[js.index(f"async function {fn}"):]
        assert "askConfirm" in body and body.index("askConfirm") < body.index(call), fn
    act = js[js.index("async function mpAct"):]
    assert act.index("askConfirm") < act.index("/action")


def test_stock_is_stored_encrypted_and_deduped_by_keyed_fingerprint():
    src = (ROOT / "services/mp_shop.py").read_text(encoding="utf-8")
    body = src[src.index("async def add_stock"):src.index("async def clear_free_stock")]
    assert "_enc(line)" in body and "_fp(line)" in body
    assert "keyed_fingerprint" in src and "encrypt_plaintext_token" in src
    assert re.search(r"FOR UPDATE SKIP LOCKED", src)


# ── Живой Postgres: покупка целиком ──────────────────────────────────────────
DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
OWNER, BUYER, BUYER2, ADMIN = 900881, 900882, 900883, 900884


@pytest.mark.skipif(not DSN, reason="нужен живой Postgres: INFRAGRAM_TEST_DSN")
def test_shop_purchase_lifecycle_postgres(monkeypatch):
    import asyncpg

    from services import provider_marketplace as mp

    monkeypatch.setenv(S.SALES_SWITCH, "1")
    monkeypatch.setenv(S.PAYOUTS_SWITCH, "1")

    async def cleanup(pool):
        pids = [r["id"] for r in await pool.fetch(
            "SELECT id FROM mp_providers WHERE owner_id=$1", OWNER)]
        if pids:
            await pool.execute("DELETE FROM mp_payouts WHERE provider_id = ANY($1::bigint[])", pids)
            await pool.execute("DELETE FROM mp_orders WHERE provider_id = ANY($1::bigint[])", pids)
            await pool.execute("DELETE FROM mp_providers WHERE id = ANY($1::bigint[])", pids)
        await pool.execute("DELETE FROM mp_credits WHERE user_id = ANY($1::bigint[])",
                           [BUYER, BUYER2, ADMIN])
        await pool.execute("DELETE FROM mp_favorites WHERE user_id = ANY($1::bigint[])", [BUYER])

    async def go():
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=3)
        try:
            await cleanup(pool)
            bps = await S.commission_bps(pool)
            prov = await mp.register_provider(pool, OWNER, "QA Shop", category="content")
            pid = prov["id"]
            await mp.set_provider_status(pool, pid, "verified", by=1)
            sid = (await mp.create_service(pool, pid, title="Канал", price_cents=150,
                                           min_qty=1, max_qty=10))["id"]
            assert (await S.set_delivery_mode(pool, sid, pid, "auto"))["stock"] == 0
            assert await S.add_stock(pool, sid, pid, "k1\nk2\nk3") == {
                "added": 3, "duplicates": 0, "free": 3}
            r = await S.add_stock(pool, sid, pid, "k3\nk4")
            assert r["added"] == 1 and r["duplicates"] == 1 and r["free"] == 4
            raw = await pool.fetchval("SELECT payload_enc FROM mp_stock_items WHERE service_id=$1 LIMIT 1", sid)
            assert raw.startswith("ENC:"), "склад лёг открытым текстом"

            with pytest.raises(PermissionError):
                await S.create_order(pool, OWNER, sid, stars_per_usd=60)
            o = await S.create_order(pool, BUYER, sid, qty=2, stars_per_usd=60)
            split = S.order_split(150, 2, bps)
            assert o["status"] == "awaiting_payment" and o["total_cents"] == split["final_cents"]
            assert o["pay_amount"] == S.stars_for(split["final_cents"], 60)
            assert (await S.stock_counts(pool, sid))["reserved"] == 2
            with pytest.raises(ValueError):     # на складе осталось 2, просят 3
                await S.create_order(pool, BUYER2, sid, qty=3, stars_per_usd=60)
            assert (await S.stock_counts(pool, sid))["free"] == 2, "неудачный заказ не вернул резерв"

            payload = S.make_payload(o["checkout_ref"])
            assert S.precheck_verdict(await S.orders_for_payload(pool, payload), BUYER,
                                      o["pay_amount"], "XTR") is None
            paid = await S.confirm_stars_payment(pool, payload, BUYER, "ch-qa-1", o["pay_amount"])
            assert paid[0]["status"] == "delivered"
            assert await S.confirm_stars_payment(pool, payload, BUYER, "ch-qa-1", o["pay_amount"]) == []
            view = await S.get_order(pool, o["id"], BUYER)
            assert view["items"] == ["k1", "k2"] and "dispute" in view["actions"]
            assert (await S.get_order(pool, o["id"], OWNER))["items"] == []
            assert await S.get_order(pool, o["id"], BUYER2) is None

            b = await S.balance(pool, pid)
            assert b["held_cents"] == 300 and b["available_cents"] == 0
            await pool.execute("UPDATE mp_orders SET release_at=now()-interval '1 minute' WHERE id=$1", o["id"])
            await S.release_due(pool)
            b = await S.balance(pool, pid)
            assert b["available_cents"] == 300 and b["held_cents"] == 0
            await S.add_review(pool, o["id"], BUYER, 5, "ок")
            assert float((await mp.get_provider(pool, pid))["rating"]) == 5.0

            x = await S.request_payout(pool, pid, 200, method="usdt_trc20", wallet="T" * 34)
            with pytest.raises(PermissionError):
                await S.request_payout(pool, pid, 50, method="usdt_trc20", wallet="T" * 34)
            assert (await S.set_payout_status(pool, x["id"], "paid", by=ADMIN))["status"] == "paid"
            with pytest.raises(ValueError):
                await S.request_payout(pool, pid, 150, method="usdt_trc20", wallet="T" * 34)

            # ручная выдача, спор и возврат; тестовая покупка не входит в баланс
            sid2 = (await mp.create_service(pool, pid, title="Дизайн", price_cents=1000))["id"]
            t = await S.create_order(pool, ADMIN, sid2, method="test", is_admin=True)
            assert t["status"] == "paid"
            with pytest.raises(LookupError):
                await S.act(pool, t["id"], BUYER2, "deliver", text="x")
            with pytest.raises(ValueError):
                await S.act(pool, t["id"], OWNER, "deliver")
            await S.act(pool, t["id"], OWNER, "deliver", text="figma.com/file/1")
            assert (await S.get_order(pool, t["id"], ADMIN))["delivery"] == "figma.com/file/1"
            await S.act(pool, t["id"], ADMIN, "dispute", text="не открывается")
            with pytest.raises(PermissionError):
                await S.act(pool, t["id"], OWNER, "release")
            assert (await S.act(pool, t["id"], ADMIN, "refund", is_admin=True))["status"] == "refunded"
            assert (await S.balance(pool, pid))["held_cents"] == 0

            # оплата по истёкшему счёту: резерв вернулся, позиции берутся из свободных
            o2 = await S.create_order(pool, BUYER2, sid, qty=2, stars_per_usd=60)
            await pool.execute("UPDATE mp_orders SET expires_at=now()-interval '1 minute' WHERE id=$1", o2["id"])
            await S.release_due(pool)
            assert await pool.fetchval("SELECT status FROM mp_orders WHERE id=$1", o2["id"]) == "expired"
            late = await S.confirm_stars_payment(pool, S.make_payload(o2["checkout_ref"]),
                                                 BUYER2, "ch-qa-2", o2["pay_amount"])
            assert late[0]["status"] == "delivered"
            assert await S.stock_counts(pool, sid) == {"free": 0, "reserved": 0, "sold": 4}
            assert await S.count_orders(pool, provider_id=pid) == len(
                await S.list_orders(pool, provider_id=pid)) == 3

            # корзина одной оплатой; возврат одной позиции — на баланс магазина,
            # последней — звёздами (Telegram возвращает только платёж целиком)
            sid3 = (await mp.create_service(pool, pid, title="Пост", price_cents=500,
                                            params_schema=[{"name": "Ссылка"}]))["id"]
            with pytest.raises(ValueError):
                await S.checkout(pool, BUYER, [{"service_id": sid3}], stars_per_usd=60)
            res = await S.checkout(pool, BUYER, [{"service_id": sid3, "params": {"Ссылка": "t.me/x"}},
                                                 {"service_id": sid2, "qty": 2}], stars_per_usd=60)
            pl = S.make_payload(res["checkout_ref"])
            got = await S.confirm_stars_payment(pool, pl, BUYER, "ch-qa-cart", res["pay_amount"])
            assert [x["status"] for x in got] == ["paid", "paid"]
            refunded = []

            async def fake_refund(row):
                refunded.append(row["id"])
            a, b2 = res["orders"]
            assert (await S.get_order(pool, a["id"], BUYER))["params"] == {"Ссылка": "t.me/x"}
            await S.act(pool, a["id"], BUYER, "dispute", text="не то")
            r = await S.act(pool, a["id"], ADMIN, "refund", is_admin=True, refund_fn=fake_refund)
            assert r["resolution"] == "refund:credit" and not refunded
            assert await S.credit(pool, BUYER) == a["total_cents"]
            await S.act(pool, b2["id"], BUYER, "dispute", text="и это")
            r = await S.act(pool, b2["id"], ADMIN, "refund", is_admin=True, refund_fn=fake_refund)
            assert r["resolution"] == "refund:stars" and refunded == [b2["id"]]
            sid5 = (await mp.create_service(pool, pid, title="Мелочь", price_cents=100))["id"]
            pc = await S.checkout(pool, BUYER, [{"service_id": sid5}], method="credit")
            assert pc["orders"][0]["status"] == "paid"
            assert await S.credit(pool, BUYER) == a["total_cents"] - pc["total_cents"]

            assert await S.toggle_favorite(pool, BUYER, sid) is True
            assert (await S.service_page(pool, sid, BUYER))["favorite"] is True
            assert await S.toggle_favorite(pool, BUYER, sid) is False
            assert (await S.provider_page(pool, pid))["services"]
            await S.post_message(pool, pc["orders"][0]["id"], OWNER, "делаю")
            before = (await S.counters(pool, BUYER))["buyer"]["unread"]
            await S.get_order(pool, pc["orders"][0]["id"], BUYER)
            assert (await S.counters(pool, BUYER))["buyer"]["unread"] == before - 1
            assert (await S.counters(pool, OWNER))["seller"]["to_deliver"] >= 1
        finally:
            await cleanup(pool)
            await pool.close()

    asyncio.new_event_loop().run_until_complete(go())


def test_the_order_slices_do_not_invent_their_own_words():
    """Чипы состояний берут слова из STATUS_RU, а не из своего словаря.

    На вкладке «Заказы» был один плоский список: «спор» и «ждёт оплаты»
    искались прокруткой, хотя срез по состоянию ручка умеет давно — им
    пользуется админский экран. Теперь срез есть и у покупателя, а числа
    считает сервер по ВСЕМ заказам отбора, а не по странице.

    Главное, что здесь стережётся: экран не заводит второго словаря
    состояний заказа. Слова приходят из services/mp_shop.STATUS_RU — той же
    двери, которой подписан заказ в списке, в карточке и в поиске.
    """
    from tests.miniapp_source import js_function

    chips = js_function("_mpOrderChips")
    assert "MPS.ostatusRu" in chips, (
        "слова состояний берутся не с сервера — появился второй словарь")
    assert "MPS.ocounts" in chips, "числа на чипах считаются по странице"
    for word in S.STATUS_RU.values():
        assert word not in chips, (
            f"слово состояния «{word}» вписано в экран: разойдётся с "
            "mp_shop.STATUS_RU при первом же изменении")
    load = js_function("loadMpMarket")
    assert "status=' + encodeURIComponent(MPS.ostatus)" in load, (
        "срез не уходит на сервер — чип резал бы загруженную страницу")
    assert "d.status_ru" in load and "d.counts" in load, (
        "экран не забирает ни слов, ни чисел среза")


@pytest.mark.skipif(not DSN, reason="нужен живой Postgres: INFRAGRAM_TEST_DSN")
def test_the_order_slice_counts_every_order_not_the_page(monkeypatch):
    monkeypatch.setenv(S.SALES_SWITCH, "1")

    import asyncpg

    from services import provider_marketplace as mp

    async def go():
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=3)

        async def clean():
            pids = [r["id"] for r in await pool.fetch(
                "SELECT id FROM mp_providers WHERE owner_id=$1", OWNER)]
            if pids:
                await pool.execute(
                    "DELETE FROM mp_orders WHERE provider_id = ANY($1::bigint[])", pids)
                await pool.execute(
                    "DELETE FROM mp_providers WHERE id = ANY($1::bigint[])", pids)
        try:
            await clean()
            prov = await mp.register_provider(pool, OWNER, "QA Срезы", category="content")
            pid = prov["id"]
            await mp.set_provider_status(pool, pid, "verified", by=1)
            sid = (await mp.create_service(pool, pid, title="Услуга",
                                           price_cents=100, min_qty=1, max_qty=5))["id"]
            for _ in range(3):
                await S.create_order(pool, BUYER, sid, stars_per_usd=60)
            ids = [r["id"] for r in await pool.fetch(
                "SELECT id FROM mp_orders WHERE buyer_id=$1 ORDER BY id", BUYER)]
            await pool.execute("UPDATE mp_orders SET status='disputed' WHERE id=$1", ids[0])
            counts = await S.count_orders_by_status(pool, buyer_id=BUYER)
            assert counts.get("disputed") == 1, counts
            assert counts.get("awaiting_payment") == 2, counts
            # Срез НЕ считает сам себя: отбор по состоянию убран из счёта.
            assert sum(counts.values()) == 3, counts
        finally:
            await clean()
            await pool.close()

    loop = asyncio.new_event_loop()
    try:
        loop.run_until_complete(go())
    finally:
        loop.close()
