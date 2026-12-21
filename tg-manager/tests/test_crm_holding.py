"""Холдинг из точек: сравнение ботов-продавцов за неделю, без ИИ."""
import asyncio
from pathlib import Path

from services import crm_holding as H
from services import crm_weekly as W


def _p(bid, user, dialogs, orders, cur="UAH", cents=0):
    return {"bot_id": bid, "username": user, "dialogs": dialogs, "orders": orders,
            "revenue": {cur: (orders, cents)} if orders else {}}


def test_single_bot_owner_gets_none():
    assert H.line([]) is None
    assert H.line([_p(1, "shop", 40, 14)]) is None
    # вторая точка без активности за неделю — не считается
    assert H.line([_p(1, "shop", 40, 14), _p(2, "idle", 0, 0)]) is None


def test_conversion_math_and_main_currency():
    c = H.compare([_p(1, "a", 40, 14, cents=1400000), _p(2, "b", 25, 3, cents=90000),
                   {"bot_id": 3, "username": None, "dialogs": 0, "orders": 2,
                    "revenue": {"USD": (2, 5000)}}])
    assert c["currency"] == "UAH"
    by = {x["bot_id"]: x for x in c["points"]}
    assert by[1]["conv"] == 0.35 and by[2]["conv"] == 0.12
    assert by[3]["conv"] is None and by[3]["cents"] == 0 and by[3]["orders"] == 2
    assert [x["bot_id"] for x in c["points"]] == [1, 2, 3]


def test_line_text_and_weak_point():
    t = H.line([_p(1, "shop_kiev", 40, 14, cents=5200000), _p(2, "shop_lviv", 25, 3, cents=90000)])
    assert t.startswith("🏬 По точкам за неделю: @shop_kiev — 14 заказов из 40 диалогов (35%), 52 000 UAH")
    assert "@shop_lviv — 3 из 25 (12%), 900 UAH" in t
    assert "Точка @shop_lviv закрывает заявки реже" in t


def test_weak_rule_needs_half_and_ten_dialogs():
    # мало диалогов — не называем
    assert "реже" not in H.line([_p(1, "a", 40, 14), _p(2, "b", 9, 1)])
    # больше половины лучшей — не называем
    assert "реже" not in H.line([_p(1, "a", 40, 14), _p(2, "b", 20, 4)])
    # ровно половина — называем
    assert "Точка @b" in H.line([_p(1, "a", 40, 20), _p(2, "b", 20, 5)])
    # у всех ноль заказов — сравнивать нечего
    assert "реже" not in H.line([_p(1, "a", 40, 0), _p(2, "b", 20, 0)])


def test_escaping_and_fallback_name():
    t = H.line([_p(1, "<b>x</b>", 10, 2), _p(77, None, 10, 1)])
    assert "@&lt;b&gt;x&lt;/b&gt;" in t and "<b>" not in t
    assert "бот №77" in t


def test_points_from_rows_merges_currencies():
    pts = H.points_from_rows([
        {"bot_id": 1, "username": "a", "dialogs": 5, "currency": "uah", "orders": 2, "cents": 100},
        {"bot_id": 1, "username": "a", "dialogs": 5, "currency": "USD", "orders": 1, "cents": 50},
        {"bot_id": 2, "username": None, "dialogs": 3, "currency": None, "orders": 0, "cents": 0}])
    by = {p["bot_id"]: p for p in pts}
    assert by[1]["orders"] == 3 and by[1]["dialogs"] == 5
    assert by[1]["revenue"] == {"UAH": (2, 100), "USD": (1, 50)}
    assert by[2]["orders"] == 0 and by[2]["revenue"] == {}


def test_report_filters_by_owner_one_query():
    calls = []

    class Pool:
        async def fetch(self, sql, *args):
            calls.append((sql, args))
            return [{"bot_id": 1, "username": "a", "dialogs": 4, "currency": "UAH", "orders": 1, "cents": 10}]

    pts = asyncio.run(H.report(Pool(), 42))
    assert len(calls) == 1 and calls[0][1] == (42,)
    sql = calls[0][0]
    assert sql.count("owner_id = $1") == 2 and "added_by = $1" in sql
    assert "status <> 'cancelled'" in sql
    assert pts[0]["orders"] == 1


def test_weekly_wiring():
    assert "anthropic" not in Path(H.__file__).read_text()
    assert "crm_holding" in Path(W.__file__).read_text()
    t = W.digest_text({"points": "🏬 По точкам за неделю: @a — 1 заказ из 2 диалогов (50%)."})
    assert "🏬 По точкам за неделю" in t
