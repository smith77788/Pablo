"""«Тайная цена» (services/blind_price): правила честности.

Сверяется то, что обещано клиенту в первом сообщении: цена клиента не
видна продавцу при несовпадении, минимум не вычисляется из итога, одна
попытка на товар в сутки, без включённого флага кнопки нет вовсе.
"""
import asyncio
from datetime import datetime, timedelta, timezone

from services import blind_price as bp


def test_floor_is_price_minus_allowed_discount():
    assert bp.floor_cents(10000, 10) == 9000
    assert bp.floor_cents(999, 10) == 900       # округление в пользу продавца
    assert bp.floor_cents(10000, 0) is None      # скидка не разрешена — механики нет
    assert bp.floor_cents(0, 10) is None
    assert bp.floor_cents(10000, 100) is None


def test_bid_parsing():
    assert bp.parse_bid("450") == 45000
    assert bp.parse_bid("готов за 1 500") == 150000
    assert bp.parse_bid("99,9") == 9990
    assert bp.parse_bid("2к") == 200000
    assert bp.parse_bid("не знаю") is None


def test_match_is_at_client_price_and_never_above_list():
    assert bp.evaluate(9500, 9000, 10000) == {"matched": True, "price_cents": 9500}
    assert bp.evaluate(12000, 9000, 10000) == {"matched": True, "price_cents": 10000}
    assert bp.evaluate(8999, 9000, 10000) == {"matched": False, "price_cents": None}


def test_result_does_not_reveal_the_floor():
    # Середину не берём: из середины и своей цены клиент вычислил бы минимум.
    floor = 9000
    for bid in (9000, 9300, 9999):
        assert bp.evaluate(bid, floor, 10000)["price_cents"] == bid


def test_haggling_is_detected():
    assert bp.wants_offer("А будет дешевле?")
    assert bp.wants_offer("Дороговато, скидку дадите?")
    assert not bp.wants_offer("Когда доставка?")


# ── Ход с базой: поддельный пул по тексту запроса ───────────────────────────

class Pool:
    def __init__(self, enabled=True, pct=10):
        self.persona = {"id": 7, "owner_id": 42, "bot_id": 5, "is_active": True,
                        "blind_price_enabled": enabled, "discount_max_percent": pct}
        self.product = {"id": 3, "persona_id": 7, "owner_id": 42, "name": "Кресло <A>",
                        "price_cents": 10000, "currency": "USD", "is_active": True}
        self.bids, self.seq = [], 0

    async def fetchrow(self, q, *a):
        if "FROM bot_sales_personas" in q:
            return dict(self.persona)
        if "FROM bot_sales_products" in q:
            ok = a[0] == self.product["id"] and a[1] == 7 and a[2] == 42
            return dict(self.product) if ok else None
        if "FROM blind_price_bids" in q:
            rows = [b for b in self.bids if b["bot_id"] == a[0] and b["chat_id"] == a[1]
                    and b["status"] == "pending"]
            return dict(rows[-1]) if rows else None
        raise AssertionError(q)

    async def fetchval(self, q, *a):
        if q.startswith("SELECT 1 FROM blind_price_bids"):
            since = datetime.now(timezone.utc) - timedelta(hours=a[3])
            return 1 if any(b["bot_id"] == a[0] and b["chat_id"] == a[1] and b["product_id"] == a[2]
                            and b["status"] != "pending" and b["created_at"] > since
                            for b in self.bids) else None
        if q.startswith("UPDATE blind_price_bids"):
            for b in self.bids:
                if b["id"] == a[0] and b["status"] == "pending":
                    b.update(status=a[1], bid_cents=a[2], price_cents=a[3])
                    return b["id"]
            return None
        raise AssertionError(q)

    async def execute(self, q, *a):
        if q.startswith("DELETE FROM blind_price_bids WHERE bot_id"):
            self.bids = [b for b in self.bids if not (b["bot_id"] == a[0] and b["chat_id"] == a[1]
                                                      and b["status"] == "pending")]
        elif q.startswith("DELETE FROM blind_price_bids WHERE id"):
            self.bids = [b for b in self.bids if b["id"] != a[0]]
        elif q.startswith("INSERT INTO blind_price_bids"):
            self.seq += 1
            self.bids.append({"id": self.seq, "owner_id": a[0], "bot_id": a[1], "chat_id": a[2],
                              "product_id": a[3], "currency": a[4], "status": "pending",
                              "bid_cents": None, "price_cents": None,
                              "created_at": datetime.now(timezone.utc)})
        else:
            raise AssertionError(q)


def run(c):
    return asyncio.run(c)


def test_miss_keeps_client_price_secret_and_blocks_retry_for_a_day():
    pool = Pool()
    intro = run(bp.start(pool, 5, 100, 3))
    assert "не увидит" in intro and "&lt;A&gt;" in intro          # имя товара экранировано
    row = run(bp.pending(pool, 5, 100))
    res = run(bp.submit(pool, row, "80"))
    assert res["matched"] is False and res["reply"] == bp.MISS_TEXT
    assert "90" not in res["reply"]                                 # минимум не назван
    assert pool.bids[0]["status"] == "missed" and pool.bids[0]["bid_cents"] is None
    assert run(bp.start(pool, 5, 100, 3)) == bp.ALREADY_TEXT


def test_match_hands_over_at_client_price():
    pool = Pool()
    run(bp.start(pool, 5, 100, 3))
    res = run(bp.submit(pool, run(bp.pending(pool, 5, 100)), "Готов за 95"))
    assert res["matched"] is True and "95.00 USD" in res["reply"]
    assert "Ваш минимум соблюдён" in res["summary"]
    assert pool.bids[0]["price_cents"] == 9500


def test_non_number_keeps_attempt_open():
    pool = Pool()
    run(bp.start(pool, 5, 100, 3))
    res = run(bp.submit(pool, run(bp.pending(pool, 5, 100)), "хм, а сколько не жалко?"))
    assert res["reply"] == bp.ASK_NUMBER_TEXT and pool.bids[0]["status"] == "pending"


def test_second_delivery_of_same_answer_is_not_a_new_attempt():
    pool = Pool()
    run(bp.start(pool, 5, 100, 3))
    row = run(bp.pending(pool, 5, 100))
    assert run(bp.submit(pool, row, "80"))["matched"] is False
    assert run(bp.submit(pool, row, "80")) is None


def test_off_unless_owner_enabled_it():
    assert run(bp.start(Pool(enabled=False), 5, 100, 3)) is None
    assert run(bp.start(Pool(pct=0), 5, 100, 3)) is None
    assert run(bp.offer_for(Pool(enabled=False), 5, Pool(enabled=False).persona, ["дешевле?"])) is None
