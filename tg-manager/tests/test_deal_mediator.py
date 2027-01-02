"""Посредник сделки: цена выбрана до ставки агента, ставка на цену не влияет."""
import asyncio
import hashlib

from services import deal_mediator as dm


class Pool:
    def __init__(self, used=0, prod=None):
        self.used, self.prod, self.rows, self.updates = used, prod, [], []

    async def fetchrow(self, q, *a):
        if "FROM bot_sales_products" in q:
            return self.prod
        if q.startswith("UPDATE agent_deal_offers SET status = CASE"):
            token, _bot, caller, mx, _ttl = a
            r = next((r for r in self.rows if r["token"] == token and r["caller"] == caller
                      and r["status"] == "sealed"), None)
            if not r:
                return None
            r["status"] = "matched" if r["sealed_cents"] <= mx else "missed"
            return r
        return None

    async def fetchval(self, q, *a):
        return self.used

    async def execute(self, q, *a):
        keys = ("token", "owner_id", "bot_id", "product_id", "qty", "list_cents",
                "sealed_cents", "seal_salt", "seal_hash", "currency", "caller")
        self.rows.append(dict(zip(keys, a), status="sealed"))


P = {"id": 1, "owner_id": 7, "bot_id": 9, "bot_username": "shop_bot", "discount_max_percent": 20}
PROD = {"id": 3, "price_cents": 10_000, "currency": "UAH"}


def run(c):
    return asyncio.new_event_loop().run_until_complete(c)


def test_печать_и_честная_сделка():
    pool = Pool(prod=PROD)
    s = run(dm.seal(pool, P, "c1", 3, 2))
    row = pool.rows[0]
    assert 8_000 <= row["sealed_cents"] <= 10_000 and row["sealed_cents"] % 100 == 0
    assert s["sha256"] == hashlib.sha256(f"{row['sealed_cents']}:{row['seal_salt']}".encode()).hexdigest()
    r = run(dm.bid(pool, P, "c1", s["seal_id"], 10_000))
    assert r["deal"] and r["unit_cents"] == row["sealed_cents"] and r["total_cents"] == 2 * row["sealed_cents"]
    assert r["confirm_url"] == f"https://t.me/shop_bot?start=q-{row['token']}"
    assert run(dm.bid(pool, P, "c1", s["seal_id"], 10_000)) == {"error": "seal not found, already used or expired"}


def test_мимо_цена_остаётся_закрытой():
    pool = Pool(prod=PROD)
    s = run(dm.seal(pool, P, "c1", 3, 1))
    r = run(dm.bid(pool, P, "c1", s["seal_id"], 1))
    assert r["deal"] is False and "salt" not in r and "unit_cents" not in r


def test_чужой_агент_не_раскроет_печать():
    pool = Pool(prod=PROD)
    s = run(dm.seal(pool, P, "c1", 3, 1))
    assert "error" in run(dm.bid(pool, P, "c2", s["seal_id"], 10_000))


def test_одна_печать_в_сутки_и_без_скидки_цена_прайса():
    assert "error" in run(dm.seal(Pool(used=1, prod=PROD), P, "c1", 3, 1))
    pool = Pool(prod=PROD)
    run(dm.seal(pool, dict(P, discount_max_percent=0), "c1", 3, 1))
    assert pool.rows[0]["sealed_cents"] == 10_000
    assert "error" in run(dm.seal(Pool(prod=None), P, "c1", 3, 1))


def test_чистые_помощники():
    assert dm.parse_int("5", 1, 10) == 5 and dm.parse_int(True, 0, 1) is None
    assert dm.parse_int(2.5, 0, 9) is None and dm.parse_int(11, 1, 10) is None
    a = dm.caller_key("1.2.3.4", "s")
    assert a == dm.caller_key("1.2.3.4", "s") != dm.caller_key("1.2.3.5", "s") and "1.2.3.4" not in a
    items = [{"id": 2, "name": "b", "price_cents": 5}, {"id": 1, "name": "a", "price_cents": 3}]
    assert dm.price_list_seal(items) == dm.price_list_seal(list(reversed(items)))
    assert "SHA-256" in dm.claim_text("Чай", 2, 500, "UAH", "abc")
