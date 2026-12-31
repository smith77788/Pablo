"""Сеть магазинов по городам Гео-сети: экран сети, копия точки по городам, ссылка в каналах.

Раньше магазин переносился в бота каждого города копией точки по одному, город в
копиях оставался английским («Магазин · Warsaw»), «в Варшаве» не менялось на «в
Берлине», цены в злотых уезжали в Берлин, токен оплаты чужого бота копировался, а
ссылку на бота в уже созданный канал города владелец вставлял руками. Здесь
проверяется весь путь на настоящем Postgres и чистые правила без базы.
"""
import asyncio
import glob
import os
import re

import pytest

from services import city_names_ru as ru
from services import geo_shop_network as gsn

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


# ── Чистые правила ──────────────────────────────────────────────────────────

def test_русские_названия_городов_пресетов():
    import services.geo_data as g
    slugs = set()
    for name in dir(g):
        val = getattr(g, name)
        if name.isupper() and isinstance(val, (list, tuple)):
            slugs |= {it.get("city_slug") for it in val if isinstance(it, dict) and it.get("city_slug")}
    missing = sorted(s for s in slugs if s not in ru.RU)
    assert not missing, f"город пресета без русского имени: {missing}"
    assert ru.ru_name("warsaw", "Warsaw") == "Варшава"
    assert ru.ru_name("unknown_city", "Somewhere") == "Somewhere", "чего нет в словаре — как в плане"


def test_падежи():
    assert ru.forms("Варшава") == {"nom": "Варшава", "gen": "Варшавы", "dat": "Варшаве",
                                   "acc": "Варшаву", "prep": "Варшаве"}
    assert ru.forms("Прага")["gen"] == "Праги"
    assert ru.forms("Берлин")["prep"] == "Берлине" and ru.forms("Берлин")["acc"] == "Берлин"
    assert ru.forms("Брюссель")["gen"] == "Брюсселя"
    assert ru.forms("Казань")["prep"] == "Казани"
    assert ru.forms("София")["acc"] == "Софию"
    assert ru.forms("Осло")["prep"] == "Осло", "несклоняемое не портится"
    assert ru.forms("Афины")["prep"] == "Афинах"
    assert ru.forms("Ростов-на-Дону")["prep"] == "Ростове-на-Дону"
    assert ru.forms("Warsaw")["prep"] == "Warsaw", "латиница не склоняется"


def test_город_в_тексте_меняется_с_падежом():
    src, dst = ru.forms("Варшава"), ru.forms("Берлин")
    text = "Магазин Варшава. Доставка по Варшаве, склад в Варшаве, едем в Варшаву, из Варшавы."
    assert ru.localize(text, src, dst) == (
        "Магазин Берлин. Доставка по Берлину, склад в Берлине, едем в Берлин, из Берлина.")
    back = ru.localize("Еду в Берлин. Берлин рядом. Живу в Берлине. К Берлину.",
                       ru.forms("Берлин"), ru.forms("Вена"))
    assert back == "Еду в Вену. Вена рядом. Живу в Вене. К Вене."
    assert ru.localize("Варшавянка и варшавский", src, dst) == "Варшавянка и варшавский", (
        "часть другого слова не трогаем")
    assert ru.localize(None, src, dst) is None


def test_метка_ссылка_пост_оплата():
    assert gsn.start_param("warsaw") == "city-warsaw"
    assert gsn.start_param("кириллица") == ""
    from services.security import validate_start_param
    assert validate_start_param(gsn.start_param("sankt peterburg/old"))
    forms = ru.forms("Варшава")
    post = gsn.render_post("{{CITY}}: заказ в {{CITY_PREP}}, доставка из {{CITY_GEN}}. {{BOT_LINK}}", forms,
                           "https://t.me/b?start=city-warsaw")
    assert post == "Варшава: заказ в Варшаве, доставка из Варшавы. https://t.me/b?start=city-warsaw"
    assert gsn.fill_bot_link("А\nСсылка: {{BOT_LINK}}\nБ", "") == "А\nБ", "без бота строки со ссылкой нет"
    assert gsn.payment_state({"payment_in_chat": "stars", "stars_per_unit": 50}) == "stars"
    assert gsn.payment_state({"payment_in_chat": "provider", "has_token": False}) == "no_token"
    assert gsn.payment_state({"payment_in_chat": ""}) == "off"
    assert gsn.post_state(None) == "none" and gsn.post_state("pending") == "queued"
    assert gsn.LOCAL_CURRENCY["de"] == "EUR" and gsn.LOCAL_CURRENCY["pl"] == "PLN"


def test_первый_пост_гео_канала_подставляет_ссылку_на_бота_города():
    src = open(os.path.join(ROOT, "services", "op_drivers", "presence.py"), encoding="utf-8").read()
    assert src.index("city_bot_link(") < src.index("fill_bot_link(_fp_tpl") < src.index("_rt(_fp_tpl")
    html = open(os.path.join(ROOT, "mini_app", "index.html"), encoding="utf-8").read()
    assert "{{BOT_LINK}}" in html


def test_маршруты_и_экран():
    js = open(os.path.join(ROOT, "mini_app", "screens", "sales_manager.js"), encoding="utf-8").read()
    assert "import(new URL('shop_network.js', document.baseURI))" in js
    assert "spNetwork(_spCurrent)" in js and "tool('🌐', 'Сеть магазинов', 'network')" in js
    mod = open(os.path.join(ROOT, "mini_app", "shop_network.js"), encoding="utf-8").read()
    for path in ("/api/miniapp/sales/network", "/api/miniapp/sales/network/label",
                 "/api/miniapp/sales/network/posts", "/geo_deploy"):
        assert path in mod, path
    assert "export async function openNetwork" in mod
    routes = open(os.path.join(ROOT, "services", "mini_app_shop_network.py"), encoding="utf-8").read()
    assert routes.count("_get_uid(request)") == routes.count("app.router.add_"), "каждая ручка — по владельцу"


# ── Настоящий Postgres ──────────────────────────────────────────────────────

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


OWN, OTHER = 990_778_001, 990_778_002
B_WAW, B_BER, B_PRG, B_BUSY, B_FOREIGN, B_PLAIN = (990_778_101, 990_778_102, 990_778_103,
                                                   990_778_104, 990_778_105, 990_778_106)
BOTS = [B_WAW, B_BER, B_PRG, B_BUSY, B_FOREIGN, B_PLAIN]
CH = {"warsaw": -100990778201, "berlin": -100990778202, "prague": -100990778203, "madrid": -100990778204}


async def _cleanup(pool):
    for t in ("bot_sales_products", "bot_sales_faq", "bot_sales_delivery", "bot_sales_promos",
              "bot_sales_personas", "geo_city_labels", "geo_shop_link_posts", "operation_queue",
              "managed_channels"):
        await pool.execute(f"DELETE FROM {t} WHERE owner_id = ANY($1::bigint[])", [OWN, OTHER])
    await pool.execute("DELETE FROM global_presence_plans WHERE owner_id = ANY($1::bigint[])", [OWN, OTHER])
    await pool.execute("DELETE FROM managed_bots WHERE bot_id = ANY($1::bigint[])", BOTS)


async def _seed(pool):
    from services import bot_sales_persona as bsp
    for bot_id, user, owner in ((B_WAW, "wawa_shop_bot", OWN), (B_BER, "ber_shop_bot", OWN),
                                (B_PRG, "prg_shop_bot", OWN), (B_BUSY, "busy_shop_bot", OWN),
                                (B_FOREIGN, "alien_bot", OTHER), (B_PLAIN, "plain_bot", OWN)):
        await pool.execute("INSERT INTO managed_bots(token, bot_id, username, added_by) VALUES($1,$2,$3,$4)",
                           f"t-gsn-{bot_id}", bot_id, user, owner)
    bots = await pool.fetchval("INSERT INTO global_presence_plans(owner_id, asset_type, name_pattern, status) "
                               "VALUES($1,'bot','Магазин {{CITY_NAME}}','done') RETURNING id", OWN)
    chans = await pool.fetchval("INSERT INTO global_presence_plans(owner_id, asset_type, name_pattern, status) "
                                "VALUES($1,'channel','Магазин {{CITY_NAME}}','done') RETURNING id", OWN)
    alien = await pool.fetchval("INSERT INTO global_presence_plans(owner_id, asset_type, name_pattern, status) "
                                "VALUES($1,'bot','x','done') RETURNING id", OTHER)
    for plan, kind, city, slug, cc, asset, status in (
            (bots, "bot", "Warsaw", "warsaw", "pl", B_WAW, "done"),
            (bots, "bot", "Berlin", "berlin", "de", B_BER, "done"),
            (bots, "bot", "Prague", "prague", "cz", B_PRG, "done"),
            (bots, "bot", "Vienna", "vienna", "at", B_BUSY, "done"),
            (bots, "bot", "Rome", "rome", "it", None, "failed"),
            (bots, "bot", "Lisbon", "lisbon", "pt", B_FOREIGN, "done"),   # чужой бот в плане владельца
            (alien, "bot", "Madrid", "madrid", "es", B_FOREIGN, "done"),
            (chans, "channel", "Warsaw", "warsaw", "pl", CH["warsaw"], "done"),
            (chans, "channel", "Berlin", "berlin", "de", CH["berlin"], "done"),
            (chans, "channel", "Prague", "prague", "cz", CH["prague"], "done")):
        await pool.execute(
            "INSERT INTO global_presence_targets(plan_id, city, city_slug, country_code, asset_type, status, "
            "result_asset_id) VALUES($1,$2,$3,$4,$5,$6,$7)", plan, city, slug, cc, kind, status, asset)
    for slug in ("warsaw", "berlin", "prague"):
        await pool.execute("INSERT INTO managed_channels(owner_id, acc_id, channel_id, title, username) "
                           "VALUES($1, 1, $2, $3, $4)", OWN, CH[slug], f"Магазин {slug}", f"shop_{slug}")
    # Канал Мадрида есть у ДРУГОГО владельца — в сеть владельца он попасть не должен.
    await pool.execute("INSERT INTO managed_channels(owner_id, acc_id, channel_id, title, username) "
                       "VALUES($1, 1, $2, 'Чужой', 'alien_madrid')", OTHER, CH["madrid"])
    src = await bsp.create_persona(pool, OWN, "Магазин · Варшава", currency="PLN",
                                   company_name="Футболки Варшава",
                                   greeting="Привет! Доставка по Варшаве, магазин в Варшаве.")
    await bsp.add_product(pool, src["id"], OWN, "Футболка", price_cents=8900)
    await bsp.update_persona(pool, src["id"], OWN, payment_in_chat="provider",
                             payment_provider_token="12345:TEST:wawa")
    await bsp.assign_to_bot(pool, src["id"], OWN, B_WAW)
    busy = await bsp.create_persona(pool, OWN, "Свой менеджер Вены")
    await bsp.assign_to_bot(pool, busy["id"], OWN, B_BUSY)
    return await bsp.get_persona(pool, src["id"]), busy


@pytest.mark.skipif(not DSN, reason="нужен живой Postgres: INFRAGRAM_TEST_DSN")
def test_сеть_магазинов_целиком_postgres(monkeypatch):
    import asyncpg
    from services import bot_sales_persona as bsp
    from services import operation_bus

    async def go():
        await _apply_schema()
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=3)
        try:
            await _cleanup(pool)
            src, busy = await _seed(pool)

            net = await gsn.network(pool, OWN, src["id"])
            cities = {c["key"]: c for c in net["cities"]}
            assert set(cities) == {"warsaw", "berlin", "prague", "vienna"}, (
                "только боты и каналы владельца; чужой бот и чужой план — не его сеть")
            assert cities["warsaw"]["city"] == "Варшава" and cities["berlin"]["city_prep"] == "Берлине"
            assert cities["warsaw"]["manager"]["is_source"] and cities["warsaw"]["manager"]["payment"] == "provider"
            assert cities["berlin"]["manager"] is None and cities["berlin"]["channel"]["channel_id"] == CH["berlin"]
            assert cities["vienna"]["channel"] is None and cities["vienna"]["manager"]["name"] == "Свой менеджер Вены"
            assert net["totals"] == {"cities": 4, "bots": 4, "managers": 2, "channels": 3, "linked_channels": 0,
                                     "payments": 1, "orders_30d": 0}
            assert net["canary_open"] is False

            # Подпись города владельцем: Прага → «Прага-центр» в копии и посте.
            forms = await gsn.set_label(pool, OWN, "prague", "Прага-центр", "Праге-центре")
            assert forms["nom"] == "Прага-центр" and forms["prep"] == "Праге-центре"
            with pytest.raises(ValueError):
                await gsn.set_label(pool, OWN, "prague", "123")

            dry = await gsn.deploy_persona(pool, OWN, src, keys=["berlin", "prague", "vienna", "warsaw"],
                                           currency_mode="local", dry_run=True)
            assert [x["city"] for x in dry["created"]] == ["Берлин", "Прага-центр"]
            assert {x["key"]: x["reason"] for x in dry["skipped"]} == {
                "warsaw": "это бот самой точки", "vienna": "у бота уже есть менеджер"}
            assert dry["source_city"] == "Варшава", "город-образец — город бота самой точки"
            assert {x["key"]: (x["currency"], x["prices_hidden"]) for x in dry["created"]} == {
                "berlin": ("EUR", True), "prague": ("CZK", True)}
            assert await pool.fetchval("SELECT count(*) FROM bot_sales_personas WHERE owner_id=$1", OWN) == 2

            res = await gsn.deploy_persona(pool, OWN, src, keys=["berlin"], currency_mode="local")
            assert [x["city"] for x in res["created"]] == ["Берлин"] and not res["failed"]
            ber = await bsp.get_persona_for_bot(pool, B_BER)
            assert ber["name"] == "Магазин · Берлин" and ber["company_name"] == "Футболки Берлин"
            assert ber["greeting"] == "Привет! Доставка по Берлину, магазин в Берлине."
            assert ber["currency"] == "EUR"
            prods = await bsp.list_products(pool, ber["id"])
            assert [(p["currency"], p["is_active"], p["price_cents"]) for p in prods] == [("EUR", False, 8900)], (
                "злотые не становятся евро: товар скрыт до цены владельца")
            assert not await pool.fetchval(
                "SELECT payment_provider_token FROM bot_sales_personas WHERE id=$1", ber["id"]), (
                "токен оплаты чужого бота не копируется")
            assert await bsp.get_persona_for_bot(pool, B_PRG) is None, "не выбранный город не трогаем"
            assert (await bsp.get_persona_for_bot(pool, B_BUSY))["id"] == busy["id"]

            same = await gsn.deploy_persona(pool, OWN, src, keys=["prague"])
            prg = await bsp.get_persona_for_bot(pool, B_PRG)
            assert same["created"][0]["name"] == prg["name"] == "Магазин · Прага-центр"
            assert prg["greeting"] == "Привет! Доставка по Прага-центр, магазин в Праге-центре."
            assert prg["currency"] == "PLN" and (await bsp.list_products(pool, prg["id"]))[0]["is_active"]
            again = await gsn.deploy_persona(pool, OWN, src)
            assert again["created"] == [], "повтор не плодит копии"
            links = await pool.fetch("SELECT bot_id, name, start_param FROM bot_deep_links "
                                     "WHERE bot_id = ANY($1::bigint[]) ORDER BY bot_id", BOTS)
            assert [(r["bot_id"], r["name"], r["start_param"]) for r in links] == [
                (B_BER, "Берлин", "city-berlin"), (B_PRG, "Прага-центр", "city-prague")]
            with pytest.raises(ValueError):
                await gsn.deploy_persona(pool, OTHER, src)

            # Пост со ссылкой в уже созданных каналах: первый раз — не больше трёх.
            calls = []

            async def fake_submit(pool_, owner, op_type, params, **kw):
                calls.append((owner, op_type, params, kw.get("label")))
                return await pool.fetchval(
                    "INSERT INTO operation_queue(owner_id, op_type, status) VALUES($1,$2,'pending') "
                    "RETURNING id", owner, op_type)
            monkeypatch.setattr(operation_bus, "submit", fake_submit)

            with pytest.raises(ValueError):
                await gsn.publish_link_posts(pool, OWN, ["berlin"], "Без ссылки")
            plan = await gsn.publish_link_posts(pool, OWN, ["warsaw", "berlin", "prague", "vienna"],
                                                "{{CITY}}: пишите {{BOT_LINK}}", dry_run=True)
            assert [x["text"] for x in plan["planned"]] == [
                "Берлин: пишите https://t.me/ber_shop_bot?start=city-berlin",
                "Варшава: пишите https://t.me/wawa_shop_bot?start=city-warsaw",
                "Прага-центр: пишите https://t.me/prg_shop_bot?start=city-prague"]
            assert {x["key"]: x["reason"] for x in plan["skipped"]} == {"vienna": "у города нет канала Гео-сети"}
            assert calls == [], "предпросмотр ничего не ставит в очередь"

            done = await gsn.publish_link_posts(pool, OWN, ["warsaw", "berlin"], "{{CITY}}: {{BOT_LINK}}")
            assert len(done["queued"]) == 2 and not done["failed"]
            assert [(c[1], c[2]["channel_ids"]) for c in calls] == [
                ("mass_publish", [CH["berlin"]]), ("mass_publish", [CH["warsaw"]])]
            assert await pool.fetchval("SELECT count(*) FROM bot_deep_links WHERE bot_id=$1", B_WAW) == 1, (
                "ссылка у исходной точки заводится до поста")
            more = await gsn.publish_link_posts(pool, OWN, ["warsaw", "berlin", "prague"], "{{BOT_LINK}}")
            assert [x["key"] for x in more["queued"]] == ["prague"], "пока проверка не прошла — всего три"
            assert {x["key"]: x["reason"] for x in more["skipped"]} == {
                "warsaw": "пост со ссылкой уже в очереди", "berlin": "пост со ссылкой уже в очереди"}
            net = await gsn.network(pool, OWN)
            assert {c["key"]: c["post"] for c in net["cities"] if c["channel"]} == {
                "warsaw": "queued", "berlin": "queued", "prague": "queued"}

            await pool.execute("UPDATE operation_queue SET status='done' WHERE owner_id=$1", OWN)
            net = await gsn.network(pool, OWN)
            assert net["canary_open"] is True and net["totals"]["linked_channels"] == 3
            assert await gsn.city_bot_link(pool, OWN, "berlin") == "https://t.me/ber_shop_bot?start=city-berlin"
            assert await gsn.city_bot_link(pool, OWN, "rome") == ""
            assert await gsn.city_bot_link(pool, OTHER, "berlin") == ""
            other = await gsn.network(pool, OTHER)
            assert [(c["key"], c["channel"]) for c in other["cities"]] == [("madrid", None)], (
                "у другого владельца — только его бот; каналы и копии первого к нему не попадают")
        finally:
            await _cleanup(pool)
            await pool.close()
    _run(go())
