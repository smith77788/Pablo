"""Сеть магазинов по городам: точка во все боты Гео-сети и ссылка с меткой города.

Раньше магазин переносился в бота каждого города копией точки по одному, а ссылку
с меткой и пост в канале города владелец делал руками сорок раз. Здесь проверяется,
что одно действие создаёт копии только в ботах Гео-сети этого владельца, не трогает
ботов, у которых менеджер уже есть, ставит город вместо города-образца, заводит ссылку
с меткой города, и что первый пост канала подставляет ссылку на бота того же города.
"""
import asyncio
import glob
import os
import re

import pytest

from services import geo_shop_network as gsn

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def test_метка_города_для_ссылки():
    assert gsn.start_param("warsaw") == "city-warsaw"
    assert gsn.start_param("", "Krakow Old Town") == "city-krakow-old-town"
    assert gsn.start_param("кириллица") == "", "без латиницы метки нет, а не мусор"
    long = gsn.start_param("x" * 200)
    assert len(long) <= 64 and long.startswith("city-")
    from services.security import validate_start_param
    assert validate_start_param(gsn.start_param("sankt peterburg/old"))
    assert gsn.link_url("shop_wawa_bot", "city-warsaw") == "https://t.me/shop_wawa_bot?start=city-warsaw"
    assert gsn.link_url("", "city-warsaw") == ""


def test_город_вместо_образца():
    assert gsn.replace_city("Магазин · Варшава. Доставка по варшава", "Варшава", "Берлин") == (
        "Магазин · Берлин. Доставка по Берлин")
    assert gsn.replace_city("Привет", "", "Берлин") == "Привет", "без образца текст не трогаем"
    assert gsn.replace_city(None, "Варшава", "Берлин") is None
    assert gsn.replace_city("Цена (1+2)", "(1+2)", "x") == "Цена x", "образец — текст, не регулярка"
    assert gsn.copy_name("Магазин · Варшава", "Варшава", "Прага") == "Магазин · Прага"
    assert gsn.copy_name("Магазин", "Варшава", "Прага") == "Магазин · Прага"
    assert gsn.copy_name("", "", "Прага") == "Точка · Прага"
    assert len(gsn.copy_name("М" * 200, "", "Прага")) == 100


def test_ссылка_в_первом_посте():
    tpl = "Магазин {{CITY_NAME}}\nПишите боту: {{BOT_LINK}}\nДоставка за день"
    assert gsn.fill_bot_link(tpl, "https://t.me/b?start=city-x") == (
        "Магазин {{CITY_NAME}}\nПишите боту: https://t.me/b?start=city-x\nДоставка за день")
    assert gsn.fill_bot_link(tpl, "") == "Магазин {{CITY_NAME}}\nДоставка за день", (
        "нет бота — строки с пустой ссылкой в канале нет")
    assert gsn.fill_bot_link("{{BOT_LINK}}", "") == ""
    assert gsn.fill_bot_link("Без ссылки", "") == "Без ссылки"


def test_первый_пост_гео_канала_подставляет_ссылку_на_бота_города():
    src = open(os.path.join(ROOT, "services", "op_drivers", "presence.py"), encoding="utf-8").read()
    i_link = src.index("city_bot_link(")
    i_fill = src.index("fill_bot_link(_fp_tpl")
    i_render = src.index("_rt(_fp_tpl")
    assert i_link < i_fill < i_render, "ссылка подставляется до разворота шаблона"
    html = open(os.path.join(ROOT, "mini_app", "index.html"), encoding="utf-8").read()
    assert "{{BOT_LINK}}" in html, "владелец видит плейсхолдер в подсказке к первому посту"


def test_маршрут_и_экран():
    js = open(os.path.join(ROOT, "mini_app", "screens", "sales_manager.js"), encoding="utf-8").read()
    assert "spGeoDeploy(0)" in js and "import('/miniapp/geo_shop_deploy.js')" in js
    mod = open(os.path.join(ROOT, "mini_app", "geo_shop_deploy.js"), encoding="utf-8").read()
    assert "export async function geoDeploy" in mod and "/geo_deploy'" in mod
    src = open(os.path.join(ROOT, "services", "mini_app_sales_setup.py"), encoding="utf-8").read()
    assert '"/api/miniapp/sales/persona/{pid}/geo_deploy"' in src


async def _apply_schema():
    import asyncpg
    conn = await asyncpg.connect(DSN)
    files = sorted(glob.glob(os.path.join(ROOT, "schema_v*.sql")),
                   key=lambda p: int(re.search(r"schema_v(\d+)", p).group(1)))
    for f in [os.path.join(ROOT, "schema.sql")] + files:
        try:
            await conn.execute(open(f, encoding="utf-8").read())
        except Exception:
            pass  # схемы идемпотентны
    await conn.close()


@pytest.mark.skipif(not DSN, reason="нужен живой Postgres: INFRAGRAM_TEST_DSN")
def test_точка_во_все_города_postgres():
    import asyncpg
    from services import bot_sales_persona as bsp

    OWN, OTHER = 990_778_001, 990_778_002
    B_WAW, B_BER, B_PRG, B_BUSY, B_FOREIGN, B_PLAIN = (990_778_101, 990_778_102, 990_778_103,
                                                       990_778_104, 990_778_105, 990_778_106)
    BOTS = [B_WAW, B_BER, B_PRG, B_BUSY, B_FOREIGN, B_PLAIN]

    async def go():
        await _apply_schema()
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=3)

        async def _cl():
            for t in ("bot_sales_products", "bot_sales_faq", "bot_sales_delivery",
                      "bot_sales_promos", "bot_sales_personas"):
                await pool.execute(f"DELETE FROM {t} WHERE owner_id = ANY($1::bigint[])", [OWN, OTHER])
            await pool.execute("DELETE FROM global_presence_plans WHERE owner_id = ANY($1::bigint[])",
                               [OWN, OTHER])
            await pool.execute("DELETE FROM managed_bots WHERE bot_id = ANY($1::bigint[])", BOTS)
        try:
            await _cl()
            for bot_id, user, owner in ((B_WAW, "wawa_shop_bot", OWN), (B_BER, "ber_shop_bot", OWN),
                                        (B_PRG, "prg_shop_bot", OWN), (B_BUSY, "busy_shop_bot", OWN),
                                        (B_FOREIGN, "alien_bot", OTHER), (B_PLAIN, "plain_bot", OWN)):
                await pool.execute("INSERT INTO managed_bots(token, bot_id, username, added_by) "
                                   "VALUES($1, $2, $3, $4)", f"t-gsn-{bot_id}", bot_id, user, owner)
            plan = await pool.fetchval(
                "INSERT INTO global_presence_plans(owner_id, asset_type, name_pattern, status) "
                "VALUES($1, 'bot', 'Магазин {{CITY_NAME}}', 'done') RETURNING id", OWN)
            alien_plan = await pool.fetchval(
                "INSERT INTO global_presence_plans(owner_id, asset_type, name_pattern, status) "
                "VALUES($1, 'bot', 'x', 'done') RETURNING id", OTHER)
            for p_id, city, slug, bot_id, status in (
                    (plan, "Варшава", "warsaw", B_WAW, "done"), (plan, "Берлин", "berlin", B_BER, "done"),
                    (plan, "Прага", "prague", B_PRG, "done"), (plan, "Вена", "vienna", B_BUSY, "done"),
                    (plan, "Рим", "rome", None, "failed"),
                    # Чужой бот в плане владельца и чужой план — не его боты.
                    (plan, "Лиссабон", "lisbon", B_FOREIGN, "done"),
                    (alien_plan, "Мадрид", "madrid", B_FOREIGN, "done")):
                await pool.execute(
                    "INSERT INTO global_presence_targets(plan_id, city, city_slug, asset_type, status, "
                    "result_asset_id) VALUES($1, $2, $3, 'bot', $4, $5)", p_id, city, slug, status, bot_id)

            src = await bsp.create_persona(pool, OWN, "Магазин · Варшава", currency="PLN",
                                           company_name="Футболки Варшава",
                                           greeting="Привет! Магазин в Варшава, помогу с размером")
            await bsp.add_product(pool, src["id"], OWN, "Футболка", price_cents=8900)
            await bsp.assign_to_bot(pool, src["id"], OWN, B_WAW)
            busy = await bsp.create_persona(pool, OWN, "Свой менеджер Вены")
            await bsp.assign_to_bot(pool, busy["id"], OWN, B_BUSY)
            src = await bsp.get_persona(pool, src["id"])

            dry = await gsn.deploy_persona(pool, OWN, src, reference_city="Варшава", dry_run=True)
            assert dry["bots"] == 4, "только боты Гео-сети этого владельца"
            assert sorted(x["city"] for x in dry["created"]) == ["Берлин", "Прага"]
            assert {x["city"]: x["reason"] for x in dry["skipped"]} == {
                "Варшава": "это бот самой точки", "Вена": "у бота уже есть менеджер"}
            assert await pool.fetchval("SELECT count(*) FROM bot_sales_personas WHERE owner_id=$1",
                                       OWN) == 2, "предпросмотр ничего не создаёт"

            res = await gsn.deploy_persona(pool, OWN, src, reference_city="Варшава")
            assert [x["city"] for x in res["created"]] == ["Берлин", "Прага"] and not res["failed"]
            ber = await bsp.get_persona_for_bot(pool, B_BER)
            assert ber["name"] == "Магазин · Берлин"
            assert ber["company_name"] == "Футболки Берлин"
            assert ber["greeting"] == "Привет! Магазин в Берлин, помогу с размером"
            assert ber["currency"] == "PLN" and len(await bsp.list_products(pool, ber["id"])) == 1
            assert (await bsp.get_persona_for_bot(pool, B_BUSY))["id"] == busy["id"], "чужой менеджер на месте"
            assert (await bsp.get_persona_for_bot(pool, B_WAW))["id"] == src["id"]
            assert await bsp.get_persona_for_bot(pool, B_FOREIGN) is None
            assert await bsp.get_persona_for_bot(pool, B_PLAIN) is None, "бот не из Гео-сети не трогаем"
            links = await pool.fetch("SELECT bot_id, name, start_param FROM bot_deep_links "
                                     "WHERE bot_id = ANY($1::bigint[]) ORDER BY bot_id", BOTS)
            assert [(r["bot_id"], r["name"], r["start_param"]) for r in links] == [
                (B_BER, "Берлин", "city-berlin"), (B_PRG, "Прага", "city-prague")]
            assert {x["city"]: x["link"] for x in res["created"]} == {
                "Берлин": "https://t.me/ber_shop_bot?start=city-berlin",
                "Прага": "https://t.me/prg_shop_bot?start=city-prague"}

            again = await gsn.deploy_persona(pool, OWN, src, reference_city="Варшава")
            assert again["created"] == [] and len(again["skipped"]) == 4, "повтор не плодит копии"
            assert await pool.fetchval("SELECT count(*) FROM bot_sales_personas WHERE owner_id=$1",
                                       OWN) == 4

            with pytest.raises(ValueError):
                await gsn.deploy_persona(pool, OTHER, src)

            # Ссылка для первого поста канала: бот того же города, ссылка не дублируется.
            assert await gsn.city_bot_link(pool, OWN, "berlin") == (
                "https://t.me/ber_shop_bot?start=city-berlin")
            assert await gsn.city_bot_link(pool, OWN, "", "варшава") == (
                "https://t.me/wawa_shop_bot?start=city-warsaw")
            assert await gsn.city_bot_link(pool, OWN, "rome") == "", "бота города нет"
            assert await gsn.city_bot_link(pool, OWN, "lisbon") == "", "чужой бот не подставляется"
            assert await gsn.city_bot_link(pool, OTHER, "berlin") == ""
            assert await pool.fetchval("SELECT count(*) FROM bot_deep_links WHERE bot_id=$1", B_BER) == 1
        finally:
            await _cl()
            await pool.close()
    _run(go())
