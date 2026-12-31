"""Поиск по своему хозяйству на живой базе: находки, группы, чужой владелец.

Шесть запросов по шести таблицам с ILIKE, ESCAPE, COALESCE и джойном —
заглушка пула подтвердила бы форму кода, а не то, что Postgres их примет и
отберёт правильные строки. Ровно этот класс ломался молча (CLAUDE.md:
«проверка текста запроса не проверяет, что база его примет»).

Запуск: INFRAGRAM_TEST_DSN=postgresql://postgres@127.0.0.1:5433/ci pytest …
"""
from __future__ import annotations

import asyncio
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
OWNER, STRANGER = 991561, 991562
BOT_ID, OTHER_BOT = 880099561, 880099562
live = pytest.mark.skipif(not DSN, reason="нужен живой Postgres: INFRAGRAM_TEST_DSN")


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


async def _clean(pool):
    ids = [OWNER, STRANGER]
    await pool.execute("DELETE FROM broadcasts WHERE bot_id = ANY($1::bigint[])",
                       [BOT_ID, OTHER_BOT])
    await pool.execute("DELETE FROM managed_bots WHERE bot_id = ANY($1::bigint[])",
                       [BOT_ID, OTHER_BOT])
    for sql in (
        "DELETE FROM network_instances WHERE owner_id = ANY($1::bigint[])",
        "DELETE FROM managed_channels WHERE owner_id = ANY($1::bigint[])",
        "DELETE FROM unified_contacts WHERE owner_id = ANY($1::bigint[])",
        "DELETE FROM operation_queue WHERE owner_id = ANY($1::bigint[])",
        "DELETE FROM tg_accounts WHERE owner_id = ANY($1::bigint[])",
        "DELETE FROM crm_deals WHERE owner_id = ANY($1::bigint[])",
        "DELETE FROM short_links WHERE owner_id = ANY($1::bigint[])",
        "DELETE FROM mp_orders WHERE buyer_id = ANY($1::bigint[])",
        "DELETE FROM mp_services WHERE provider_id IN "
        "(SELECT id FROM mp_providers WHERE owner_id = ANY($1::bigint[]))",
        "DELETE FROM mp_providers WHERE owner_id = ANY($1::bigint[])",
        "DELETE FROM bot_sales_personas WHERE owner_id = ANY($1::bigint[])",
    ):
        await pool.execute(sql, ids)


async def _seed(pool):
    await _clean(pool)
    await pool.execute("INSERT INTO network_instances(owner_id,name) VALUES($1,'Проект Вега'),($2,'Вега чужой проект')",
                       OWNER, STRANGER)
    # Слово «вега» спрятано в каждой таблице — по разным полям.
    await pool.execute(
        "INSERT INTO tg_accounts(owner_id, phone, session_str, is_active, first_name) "
        "VALUES($1,'+79990000561','s',TRUE,'Вега Иванова')", OWNER)
    await pool.execute(
        "INSERT INTO tg_accounts(owner_id, phone, session_str, is_active, first_name) "
        "VALUES($1,'+79990000562','s',TRUE,'Вега Чужая')", STRANGER)
    await pool.execute(
        "INSERT INTO managed_bots(token, bot_id, username, first_name, is_active, added_by) "
        "VALUES($1,$2,'vega_shop_bot','Вега магазин',TRUE,$3)",
        f"1:find-{BOT_ID}", BOT_ID, OWNER)
    await pool.execute(
        "INSERT INTO managed_bots(token, bot_id, username, is_active, added_by) "
        "VALUES($1,$2,'vega_other_bot',TRUE,$3)", f"1:find-{OTHER_BOT}", OTHER_BOT, STRANGER)
    acc = await pool.fetchval(
        "INSERT INTO tg_accounts(owner_id, phone, session_str, is_active) "
        "VALUES($1,'+79990000563','s',TRUE) RETURNING id", OWNER)
    await pool.execute(
        "INSERT INTO managed_channels(owner_id, acc_id, channel_id, title, type, members_count) "
        "VALUES($1,$2,-1001561,'Канал Вега','megagroup',10)", OWNER, acc)
    await pool.execute(
        "INSERT INTO unified_contacts(owner_id, first_name, last_name, company) "
        "VALUES($1,'Пётр','Вегин','Вега ООО')", OWNER)
    await pool.execute(
        "INSERT INTO broadcasts(bot_id, message_text, total_users, status, created_by) "
        "VALUES($1,'Скидка от Вега на всё',5,'completed',$2)", BOT_ID, OWNER)
    await pool.execute(
        "INSERT INTO operation_queue(owner_id, op_type, status, params, total_items, label) "
        "VALUES($1,'mass_check','done','{}'::jsonb,1,'Прогрев Вега')", OWNER)
    # Сделка и ИИ-менеджер: до 25.12.2026 экран поиска их не знал вовсе.
    await pool.execute(
        "INSERT INTO crm_deals(owner_id, title, contact, stage, value, currency, notes) "
        "VALUES($1,'Поставка Вега','ООО Ромашка','negotiation',120000,'RUB','по рекомендации')",
        OWNER)
    await pool.execute(
        "INSERT INTO bot_sales_personas(owner_id, name) VALUES($1,'Вега продажи')", OWNER)
    await pool.execute(
        "INSERT INTO short_links(code, owner_id, target_url, title, clicks) "
        "VALUES('vega1',$1,'https://example.com/landing','Лендинг Вега',7)", OWNER)
    # Заказ на площадке: дверь для него была, а группы не было ни в одном поиске.
    prov = await pool.fetchval(
        "INSERT INTO mp_providers(owner_id, slug, name) VALUES($1,'vega-prov','Вега') "
        "RETURNING id", OWNER)
    svc = await pool.fetchval(
        "INSERT INTO mp_services(provider_id, title) VALUES($1,'Прокси Вега') RETURNING id", prov)
    await pool.execute(
        "INSERT INTO mp_orders(buyer_id, service_id, provider_id, title, total_cents, "
        "currency, status, pay_ref) VALUES($1,$2,$3,'Прокси Вега',5000,'USD','paid','ref-vega')",
        OWNER, svc, prov)
    # Ловушка на джокеры: строка с процентом не должна находиться по «_».
    await pool.execute(
        "INSERT INTO tg_accounts(owner_id, phone, session_str, is_active, first_name) "
        "VALUES($1,'+79990000564','s',TRUE,'Скидка 100%')", OWNER)


@live
def test_one_query_finds_every_kind_and_only_mine():
    from services import mini_app_global_search as G

    async def go():
        import asyncpg
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=3)
        try:
            await _seed(pool)
            return (await G.search_all(pool, OWNER, "вега"),
                    await G.search_all(pool, STRANGER, "вега"),
                    await G.search_all(pool, OWNER, "Вег_"),
                    await G.search_all(pool, OWNER, "100%"))
        finally:
            try:
                await _clean(pool)
            finally:
                await pool.close()

    mine, stranger, underscore, percent = _run(go())
    assert not mine["failed"], mine["failed"]
    kinds = {g["key"]: g["items"] for g in mine["groups"]}
    assert set(kinds) == {"projects", "accounts", "bots", "channels", "contacts",
                          "broadcasts", "operations", "deals", "personas", "links", "mp"}, sorted(kinds)
    assert kinds["projects"][0]["title"] == "Проект Вега"
    assert kinds["projects"][0]["fn"] == "openNetworkBuilder"
    assert kinds["accounts"][0]["title"] == "Вега Иванова"
    assert kinds["bots"][0]["title"] == "@vega_shop_bot"
    assert kinds["channels"][0]["title"] == "Канал Вега"
    assert kinds["contacts"][0]["title"] == "Пётр Вегин"
    assert kinds["operations"][0]["title"] == "Прогрев Вега"
    # Сделка: подпись несёт клиента, этап ПО-РУССКИ и сумму с валютой.
    deal = kinds["deals"][0]
    assert deal["title"] == "Поставка Вега" and deal["fn"] == "_fmOpenDeal"
    assert "ООО Ромашка" in deal["subtitle"] and "Переговоры" in deal["subtitle"]
    assert "120000.00" in deal["subtitle"] and "RUB" in deal["subtitle"], deal["subtitle"]
    assert kinds["personas"][0]["title"] == "Вега продажи"
    assert kinds["personas"][0]["fn"] == "openPersonaEditor"

    # Ссылка ведёт в раздел ссылок с тем же запросом: своего экрана у неё нет.
    link = kinds["links"][0]
    assert link["title"] == "Лендинг Вега" and link["fn"] == "openLinkSearch"
    assert link["arg"] == "vega1" and "7 переходов" in link["subtitle"], link

    # Заказ площадки: состояние по-русски, а не «paid».
    order = kinds["mp"][0]
    assert order["title"] == "Прокси Вега" and order["fn"] == "mpOpenLink"
    assert str(order["arg"]).startswith("o"), order
    assert "оплачен" in order["subtitle"] and "paid" not in order["subtitle"], order["subtitle"]
    assert "50.00 USD" in order["subtitle"], order["subtitle"]

    # У рассылки своего экрана нет: находка несёт ЗАПРОС, а не id строки.
    assert kinds["broadcasts"][0]["fn"] == "openBroadcastSearch"
    assert kinds["broadcasts"][0]["arg"] == "вега"

    # Чужое хозяйство в мои находки не попадает, и наоборот.
    assert all("Чужая" not in i["title"]
               for g in mine["groups"] for i in g["items"]), mine
    s_kinds = {g["key"]: g["items"] for g in stranger["groups"]}
    assert s_kinds["accounts"][0]["title"] == "Вега Чужая"
    assert "channels" not in s_kinds and "operations" not in s_kinds

    # Джокеры ILIKE — это символы, а не «что угодно».
    # «Вег_» — это «Вег» и подчёркивание, а не «Вег» и любой символ: иначе
    # запрос нашёл бы всю «Вегу» и поиск врал бы молча.
    assert underscore["found"] == 0, (
        "«Вег_» нашёл "
        f"{[i['title'] for g in underscore['groups'] for i in g['items']]} — "
        "значит подчёркивание ушло в базу джокером")
    assert [i["title"] for g in percent["groups"] for i in g["items"]] == ["Скидка 100%"]
