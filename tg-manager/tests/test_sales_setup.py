"""Быстрый запуск точки: прайс списком, копия точки, готовность, «О бизнесе»."""
import asyncio
import os

import pytest

from services import sales_setup as ss

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


def test_прайс_текстом_и_таблицей():
    rows, bad = ss.parse_price_list(
        "Название;Цена;Ед\nПицца Маргарита;450;шт\nКофе: 2.50 $\nЧай — 120 руб.\n"
        "Торт Наполеон 1 200\nбред без цены\nХлеб,35,шт\nЧай — 130")
    assert rows == [
        {"name": "Пицца Маргарита", "price_cents": 45000, "unit": "шт"},
        {"name": "Кофе", "price_cents": 250, "unit": ""},
        {"name": "Чай", "price_cents": 12000, "unit": ""},
        {"name": "Торт Наполеон", "price_cents": 120000, "unit": ""},
        {"name": "Хлеб", "price_cents": 3500, "unit": "шт"},
    ], "повтор названия берётся один раз"
    assert bad == ["бред без цены"]
    assert ss.parse_price_list("") == ([], [])


def test_разница_прайсов():
    rows = [{"name": "Пицца", "price_cents": 500, "unit": ""},
            {"name": "Кола", "price_cents": 150, "unit": ""},
            {"name": "Чай", "price_cents": 100, "unit": ""}]
    products = [{"id": 1, "name": "пицца", "price_cents": 450},
                {"id": 2, "name": "Чай", "price_cents": 100},
                {"id": 3, "name": "Сок", "price_cents": 200},
                {"id": 4, "name": "Старое", "price_cents": 1, "is_active": False}]
    d = ss.price_diff(rows, products)
    assert [r["name"] for r in d["new"]] == ["Кола"]
    assert d["changed"] == [{"id": 1, "name": "пицца", "old": 450, "new": 500}]
    assert d["same"] == 1 and d["missing"] == [{"id": 3, "name": "Сок"}]


def test_готовность():
    items = ss.checklist({"bot_id": None}, products=0, faqs=2, ai_ok=False,
                         ai_reason="не задан ни один ключ ИИ", team_on_shift=0,
                         pending_knowledge=3)
    oks = {i["key"]: i["ok"] for i in items}
    assert oks == {"bot": False, "price": False, "ai": False, "people": True,
                   "knowledge": None, "curator": None}
    good = ss.checklist({"bot_id": 5}, products=10, faqs=9, ai_ok=True, ai_reason="",
                        team_on_shift=2, pending_knowledge=0)
    assert all(i["ok"] for i in good) and "команда на смене (2)" in good[3]["text"]


def test_разбор_описания_бизнеса():
    out = ss.parse_autofill(
        'ок {"company_name": "Пицца Нонна", "work_start": "10:00", "work_end": "25:00", '
        '"work_days": "1-7", "greeting": "", "faq": [{"q": "Доставка?", "a": "Да"}, {"q": "x"}],'
        ' "payment_details": "карта 1234"}')
    assert out["fields"] == {"company_name": "Пицца Нонна", "work_start": "10:00",
                             "work_days": "1-7"}, "неверное время и чужие поля отброшены"
    assert out["faq"] == [{"q": "Доставка?", "a": "Да"}]
    assert ss.parse_autofill("нет json") is None
    with pytest.raises(ValueError):
        _run(ss.autofill(1, "коротко"))


def test_маршруты_и_экран():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    js = open(os.path.join(root, "mini_app", "screens", "sales_manager.js"),
              encoding="utf-8").read()
    for tail in ("/price/preview", "/price/apply", "/clone", "/readiness", "/autofill",
                 "/autofill/apply", "/learn", "/learn/file"):
        assert tail in js, tail
    src = open(os.path.join(root, "services", "mini_app_sales_setup.py"),
               encoding="utf-8").read()
    assert src.count("await _owned(request)") == src.count("app.router.add_"), (
        "каждая ручка проверяет владельца")
    assert "TASK_BACKGROUND" in open(os.path.join(root, "services", "sales_setup.py"),
                                     encoding="utf-8").read(), "дешёвая модель"


@pytest.mark.skipif(not DSN, reason="нужен живой Postgres: INFRAGRAM_TEST_DSN")
def test_копия_точки_и_прайс():
    import asyncpg
    from services import bot_sales_persona as bsp
    OWN, OTHER, BOT = 990_777_001, 990_777_002, 990_777_101

    async def go():
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=3)

        async def _cl():
            for t in ("bot_sales_products", "bot_sales_faq", "bot_sales_delivery",
                      "bot_sales_promos", "bot_sales_personas"):
                await pool.execute(f"DELETE FROM {t} WHERE owner_id = ANY($1::bigint[])",
                                   [OWN, OTHER])
            await pool.execute("DELETE FROM managed_bots WHERE bot_id=$1", BOT)
        try:
            await _cl()
            await pool.execute("INSERT INTO managed_bots(token, bot_id, username, added_by) "
                               "VALUES('t-ss-1', $1, 'shop2_bot', $2)", BOT, OWN)
            p = await bsp.create_persona(pool, OWN, "Точка 1", currency="RUB",
                                         company_name="Нонна")
            await bsp.add_product(pool, p["id"], OWN, "Пицца", price_cents=45000)
            await bsp.add_product(pool, p["id"], OWN, "Сок", price_cents=9000)
            await bsp.add_faq(pool, p["id"], OWN, "Есть доставка?", "Да, курьером")
            await bsp.add_delivery(pool, p["id"], OWN, "Курьер", price_cents=0)
            await bsp.add_promo(pool, p["id"], OWN, "OSEN", 10)

            res = await ss.apply_price(pool, p, OWN, "Пицца — 500\nКола — 150",
                                       hide_missing=True)
            assert (res["added"], res["updated"], res["hidden"]) == (1, 1, 1)
            prods = {x["name"]: x for x in await bsp.list_products(pool, p["id"])}
            assert prods["Пицца"]["price_cents"] == 50000 and prods["Кола"]["currency"] == "RUB"
            assert prods["Сок"]["is_active"] is False, "скрыт, а не удалён"

            assert await ss.clone_persona(pool, OTHER, p["id"], "Чужая") is None
            c = await ss.clone_persona(pool, OWN, p["id"], "Точка 2", BOT)
            assert c["name"] == "Точка 2" and c["company_name"] == "Нонна"
            assert c["bot_id"] == BOT and c["id"] != p["id"]
            assert len(await bsp.list_products(pool, c["id"])) == 3
            assert len(await bsp.list_faq(pool, c["id"])) == 1
            assert len(await bsp.list_delivery(pool, c["id"])) == 1
            assert len(await bsp.list_promos(pool, c["id"])) == 1
            assert (await bsp.get_persona(pool, p["id"]))["bot_id"] is None
            items = await ss.readiness(pool, c)
            assert {i["key"]: i["ok"] for i in items}["price"] is True
        finally:
            await _cl()
            await pool.close()
    _run(go())
