"""Одна доска сделок: воронка контактов и простые сделки — в одних колонках.

Сделок в продукте было две системы, и обе были видны владельцу отдельными
экранами с разными числами: «CRM — Сделки» (crm_deals — их пишут экран,
сценарии, автоответчик и коннекторы CRM; суммы с «$», нарисованным вручную,
даже у рублёвой сделки) и «Канбан сделок» (воронка контактов, contact_crm,
своя валюта у строки). «Лид 3» на одном экране и «Лид 10» на другом — и куда
смотреть, непонятно.

Теперь доска одна. Проверяется на настоящей базе, потому что запросы новые:

* простые сделки лежат в колонке своего этапа рядом с контактами, со своим
  счётом и признаком продолжения;
* сумма колонки складывается из обеих систем ПО ВАЛЮТАМ, а не в одно число;
* сделка без валюты (старая строка) считается в основной валюте владельца;
* сделка на этапе вне списка не прячется — у неё появляется колонка;
* чужие сделки на доску не попадают;
* создание сделки пишет выбранную валюту, а без выбора — основную валюту.
"""
from __future__ import annotations

import asyncio
import json
import os
import uuid

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(not DSN, reason="нужен живой Postgres: INFRAGRAM_TEST_DSN")

ME, OTHER = 7412345678, 555

_SCHEMA = [
    """CREATE TABLE unified_contacts(id uuid PRIMARY KEY, owner_id bigint NOT NULL,
           display_name text, first_name text, last_name text, username text, company text,
           telegram_user_id bigint)""",
    # Приметы заявок тут не нужны, а вот часы входящих — нужны: по ним доска
    # узнаёт, ночь ли у клиента (services/peer_night.py). Источников у часов
    # два, и второй — счётчики подписчиков ботов владельца: без его таблиц
    # запрос падал бы в тишину (fail-open), и тест проверял бы не тот путь.
    """CREATE TABLE inbox_messages(id bigserial PRIMARY KEY, owner_id bigint NOT NULL,
           account_id bigint NOT NULL, peer_user_id bigint NOT NULL, msg_id bigint NOT NULL,
           msg_date timestamptz NOT NULL DEFAULT now())""",
    """CREATE TABLE managed_bots(bot_id bigint PRIMARY KEY, added_by bigint NOT NULL)""",
    """CREATE TABLE bot_user_hours(bot_id bigint NOT NULL, user_id bigint NOT NULL,
           hour smallint NOT NULL, n integer NOT NULL DEFAULT 0,
           PRIMARY KEY (bot_id, user_id, hour))""",
    """CREATE TABLE contact_crm(id serial PRIMARY KEY, owner_id bigint NOT NULL,
           contact_id uuid NOT NULL, stage text, deal_value numeric(14,2),
           currency text DEFAULT 'USD', next_reminder_at timestamptz,
           next_reminder_text text, last_interaction_at timestamptz,
           last_message_preview text, updated_at timestamptz DEFAULT now())""",
    """CREATE TABLE crm_deals(id serial PRIMARY KEY, owner_id bigint NOT NULL,
           title text NOT NULL, contact text, stage text NOT NULL DEFAULT 'lead',
           value numeric(14,2) DEFAULT 0, notes text,
           created_at timestamptz NOT NULL DEFAULT now(),
           updated_at timestamptz NOT NULL DEFAULT now())""",
    """CREATE TABLE owner_money_settings(owner_id bigint PRIMARY KEY, currency text,
           manual_rates jsonb)""",
]


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def _db(name: str) -> str:
    from urllib.parse import urlsplit, urlunsplit
    p = urlsplit(DSN)
    return urlunsplit((p.scheme, p.netloc, "/" + name, p.query, p.fragment))


async def _with_db(body):
    import asyncpg
    name = "deals_" + uuid.uuid4().hex[:10]
    admin = await asyncpg.connect(DSN)
    await admin.execute(f'CREATE DATABASE "{name}"')
    pool = None
    try:
        pool = await asyncpg.create_pool(_db(name), min_size=1, max_size=2)
        for ddl in _SCHEMA:
            await pool.execute(ddl)
        # Миграция из репозитория, а не копия её текста.
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        for mig in ("schema_v292_crm_deal_currency.sql",
                    "schema_v695_deal_reminders.sql"):
            with open(os.path.join(root, mig), encoding="utf-8") as f:
                await pool.execute(f.read())
        return await body(pool)
    finally:
        if pool is not None:
            await pool.close()
        await admin.execute(f'DROP DATABASE IF EXISTS "{name}"')
        await admin.close()


async def _seed(pool):
    c1, c2 = uuid.uuid4(), uuid.uuid4()
    await pool.execute("INSERT INTO owner_money_settings VALUES($1,'RUB',NULL)", ME)
    await pool.executemany(
        "INSERT INTO unified_contacts(id, owner_id, display_name) VALUES($1,$2,$3)",
        [(c1, ME, "Анна"), (c2, ME, "Борис")])
    await pool.executemany(
        "INSERT INTO contact_crm(owner_id, contact_id, stage, deal_value, currency) "
        "VALUES($1,$2,$3,$4,$5)",
        [(ME, c1, "lead", 1000, "RUB"), (ME, c2, "lead", 50, "USD")])
    await pool.executemany(
        "INSERT INTO crm_deals(owner_id, title, stage, value, currency) VALUES($1,$2,$3,$4,$5)",
        [(ME, "Подписка", "lead", 2000, "RUB"),
         (ME, "Старая сделка без валюты", "lead", 300, None),
         (ME, "Внедрение", "lead", 70, "USD"),
         (ME, "Старый этап", "archived", 5, "RUB"),
         (OTHER, "Чужая", "lead", 999999, "RUB")])


def test_simple_deals_sit_in_the_same_columns_and_money_adds_up_by_currency():
    from services import mini_app_deals_board as B

    async def body(pool):
        await _seed(pool)
        main = await B.owner_main_currency(pool, ME)
        return main, await B.load_board(pool, ME, per_stage=2, main_currency=main)

    main, b = _run(_with_db(body))
    assert main == "RUB"
    cols = {c["stage"]: c for c in b["columns"]}
    lead = cols["lead"]
    assert lead["count"] == 2, "контакты в воронке посчитаны неверно"
    assert lead["deal_count"] == 3, "простые сделки не дошли до колонки своего этапа"
    assert len(lead["deals"]) == 2 and lead["deals_has_more"] is True, (
        "колонка с потолком молчит о продолжении")
    # 1000 (контакт) + 2000 + 300 (без валюты → основная) рублей; 50 + 70 долларов.
    assert lead["by_currency"] == {"RUB": 3300.0, "USD": 120.0}, lead["by_currency"]
    assert "archived" in cols and cols["archived"]["deal_count"] == 1, (
        "сделка на этапе вне списка спряталась: в итоге есть, в колонках нет")
    assert b["deals_total"] == 4, "в итог попала чужая сделка или потерялась своя"
    titles = [d["title"] for c in b["columns"] for d in c["deals"]]
    assert "Чужая" not in titles
    assert all(d["currency"] for c in b["columns"] for d in c["deals"])


def test_the_next_page_of_a_column_comes_with_currency():
    from services import mini_app_api as M

    class _Req:
        def __init__(self, **q):
            self.rel_url = type("U", (), {"query": dict(q)})()
            self.query = dict(q)
            self.headers = {}
            self.match_info = {}

    async def body(pool):
        await _seed(pool)
        from aiohttp import web
        # Ручки берут _get_uid при регистрации — подмена ДО setup_routes.
        orig = M._get_uid
        M._get_uid = lambda r: ME
        try:
            app = web.Application()
            M.setup_routes(app, pool)
            h = next(r.handler for r in app.router.routes()
                     if r.method == "GET" and r.resource.canonical == "/api/miniapp/crm/deals")
            resp = await h(_Req(stage="lead", offset="2", limit="2"))
        finally:
            M._get_uid = orig
        return json.loads(resp.body.decode())

    d = _run(_with_db(body))
    assert d["total"] == 3 and len(d["deals"]) == 1 and d["page"]["has_more"] is False
    deal = d["deals"][0]
    assert deal["currency"] in ("RUB", "USD") and deal["deal_id"] == deal["id"]


def test_create_writes_the_chosen_currency_or_the_owner_main_one():
    from services import mini_app_api as M

    class _Req:
        def __init__(self, payload):
            self._p = payload
            self.rel_url = type("U", (), {"query": {}})()
            self.query = {}
            self.headers = {}
            self.match_info = {}

        async def json(self):
            return self._p

    async def body(pool):
        await pool.execute("INSERT INTO owner_money_settings VALUES($1,'KZT',NULL)", ME)
        from aiohttp import web
        # Ручки берут _get_uid при регистрации — подмена ДО setup_routes.
        orig = M._get_uid
        M._get_uid = lambda r: ME
        try:
            app = web.Application()
            M.setup_routes(app, pool)
            h = next(r.handler for r in app.router.routes()
                     if r.method == "POST" and r.resource.canonical == "/api/miniapp/crm/deal")
            r1 = await h(_Req({"title": "В евро", "value": 10, "currency": "eur"}))
            r2 = await h(_Req({"title": "Без валюты", "value": 10}))
            bad = await h(_Req({"title": "Мусор", "value": 10, "currency": "XYZ"}))
            neg = await h(_Req({"title": "Минус", "value": -5}))
        finally:
            M._get_uid = orig
        rows = await pool.fetch("SELECT title, currency FROM crm_deals ORDER BY id")
        return r1.status, r2.status, bad.status, neg.status, [tuple(r) for r in rows]

    s1, s2, sb, sn, rows = _run(_with_db(body))
    assert (s1, s2) == (200, 200)
    assert sb == 400, "незнакомая валюта легла в базу"
    assert sn == 400, "отрицательная сумма сделки легла в базу"
    assert rows == [("В евро", "EUR"), ("Без валюты", "KZT")], rows


def test_stale_deals_are_counted_by_the_database_over_all_pages():
    """Забытых считает база и по ВСЕМ сделкам этапа.

    Доска показывает первую страницу колонки. Счёт по ней означал бы «забытых
    трое среди загруженных», и число менялось бы от нажатия «Показать ещё».
    Выигранные и проигранные в счёт не идут: их не трогают заслуженно.
    """
    from services import mini_app_deals_board as B

    async def body(pool):
        await _seed(pool)
        old = "now() - INTERVAL '40 days'"
        await pool.execute(
            "INSERT INTO crm_deals(owner_id, title, stage, value, currency, updated_at) "
            f"VALUES($1,'Забытая 1','lead',10,'RUB',{old}),"
            f"      ($1,'Забытая 2','lead',20,'RUB',{old}),"
            f"      ($1,'Выигранная давно','won',30,'RUB',{old}),"
            f"      ($1,'Проигранная давно','lost',40,'RUB',{old}),"
            f"      ($2,'Чужая забытая','lead',50,'RUB',{old})", ME, OTHER)
        # per_stage=1: в колонке загружена ОДНА карточка, а забытых две.
        board = await B.load_board(pool, ME, per_stage=1, main_currency="RUB")
        lead = next(c for c in board["columns"] if c["stage"] == "lead")
        return board, lead

    board, lead = _run(_with_db(body))
    assert lead["stale_count"] == 2, "счёт по всей базе, а не по загруженной странице"
    assert len(lead["deals"]) == 1, "страница колонки осталась одной карточкой"
    assert board["stale_total"] == 2, "чужие сделки и выигранные в счёт не идут"
    won = next((c for c in board["columns"] if c["stage"] == "won"), None)
    if won is not None:
        assert won["stale_count"] == 0


def test_the_stale_filter_finds_deals_the_first_page_never_shows():
    """Под отбором «без движения» доска отдаёт забытые, а не то, что влезло.

    Колонка грузится свежими сверху, а забытые — самые старые: именно они и
    не попадают в первую страницу. Пока отбор резал загруженное, владелец
    видел счёт забытых на колонке и пустоту под отбором.
    """
    from services import mini_app_deals_board as B

    async def body(pool):
        await _seed(pool)
        old = "now() - INTERVAL '40 days'"
        await pool.execute(
            "INSERT INTO crm_deals(owner_id, title, stage, value, currency, updated_at) "
            f"VALUES($1,'Забытая старшая','lead',10,'RUB',{old} - INTERVAL '5 days'),"
            f"      ($1,'Забытая младшая','lead',20,'RUB',{old}),"
            "       ($1,'Свежая','lead',30,'RUB', now()),"
            "       ($1,'Свежая на другом этапе','qualified',40,'RUB', now())", ME)
        # per_stage=1: без отбора видна свежая, под отбором — самая старая.
        plain = await B.load_board(pool, ME, per_stage=1, main_currency="RUB")
        stale = await B.load_board(pool, ME, per_stage=1, main_currency="RUB",
                                   stale_only=True)
        return plain, stale

    plain, stale = _run(_with_db(body))
    p_lead = next(c for c in plain["columns"] if c["stage"] == "lead")
    s_lead = next(c for c in stale["columns"] if c["stage"] == "lead")
    assert [d["title"] for d in p_lead["deals"]] == ["Свежая"]
    assert [d["title"] for d in s_lead["deals"]] == ["Забытая старшая"], \
        "под отбором приходит забытая, и самая старая вперёд"
    assert s_lead["deals_has_more"] is True, "их две, показана одна — доска об этом говорит"
    assert s_lead["count"] == 0 and s_lead["cards"] == [], \
        "карточки воронки под отбором не подмешиваются"
    assert stale["stale_only"] is True and stale["deals_total"] == 2
    # Этап, где все сделки свежие, под отбором ПУСТ: иначе отбор только
    # переставлял бы карточки, а не отбирал.
    s_q = next(c for c in stale["columns"] if c["stage"] == "qualified")
    assert s_q["deals"] == [] and s_q["deal_count"] == 0


def test_the_board_search_finds_what_the_first_page_hides():
    """Поиск по доске идёт по базе: находит и то, что не влезло в колонку.

    Колонка показывает первую страницу. Поиск по ней отвечал «не подходит под
    отбор» — то есть «такого клиента нет», хотя он есть.
    """
    from services import mini_app_deals_board as B

    async def body(pool):
        await _seed(pool)
        await pool.execute(
            "INSERT INTO crm_deals(owner_id, title, stage, value, currency, contact, notes) "
            "VALUES($1,'Поставка труб','lead',10,'RUB','Соколов','срочно'),"
            "      ($1,'Ремонт кровли','lead',20,'RUB','Петров','')," 
            "      ($2,'Чужие трубы','lead',30,'RUB','Соколов','')", ME, OTHER)
        by_title = await B.load_board(pool, ME, per_stage=30, main_currency="RUB",
                                      needle="поставка")
        by_person = await B.load_board(pool, ME, per_stage=30, main_currency="RUB",
                                       needle="соколов")
        by_note = await B.load_board(pool, ME, per_stage=30, main_currency="RUB",
                                     needle="срочно")
        none = await B.load_board(pool, ME, per_stage=30, main_currency="RUB",
                                  needle="таких нет")
        return by_title, by_person, by_note, none

    by_title, by_person, by_note, none = _run(_with_db(body))

    def deals(board):
        return sorted(d["title"] for c in board["columns"] for d in c["deals"])

    assert deals(by_title) == ["Поставка труб"], "ищем по названию; чужая сделка в поиск не попадает"
    assert deals(by_person) == ["Поставка труб"], "ищем и по имени в сделке"
    assert deals(by_note) == ["Поставка труб"], "и по заметке"
    assert deals(none) == [] and none["query"] == "таких нет"
    # Суммы колонки под поиском — по НАЙДЕННОМУ, и по валютам: сумма всей
    # воронки над тремя найденными карточками была бы красивой и неверной.
    lead = next(c for c in by_title["columns"] if c["stage"] == "lead")
    assert lead["by_currency"] == {"RUB": 10.0}
    assert lead["deal_count"] == 1 and lead["count"] == 0


def test_the_file_of_the_board_carries_only_the_picked_cards():
    """Файл доски собран из того же среза: поиск сужает и его.

    Выгрузка, которая делает свой запрос, рано или поздно начинает отдавать
    не то, что на экране. Здесь файл читает ту же ``load_board``, поэтому
    проверяем по базе: под поиском в нём ровно найденное, без поиска — всё.
    """
    from services import mini_app_deals_board as B

    async def body(pool):
        await _seed(pool)
        await pool.execute(
            "INSERT INTO crm_deals(owner_id, title, stage, value, currency, contact, notes) "
            "VALUES($1,'Поставка труб','lead',10,'RUB','Соколов','срочно'),"
            "      ($1,'Ремонт кровли','lead',20,'RUB','Петров','')", ME)
        found = await B.load_board(pool, ME, per_stage=B.BOARD_EXPORT,
                                   main_currency="RUB", needle="соколов")
        whole = await B.load_board(pool, ME, per_stage=B.BOARD_EXPORT,
                                   main_currency="RUB")
        return (B.board_csv(found["columns"], False, "соколов").decode("utf-8-sig"),
                B.board_csv(whole["columns"]).decode("utf-8-sig"))

    picked, whole = _run(_with_db(body))
    assert "Поставка труб" in picked and "Ремонт кровли" not in picked
    assert "Поиск: соколов" in picked
    assert "Поставка труб" in whole and "Ремонт кровли" in whole
    # Обрезки нет: потолок файла выше, чем сделок в базе.
    assert "и ещё" not in whole


def test_the_due_filter_finds_what_the_first_page_hides():
    """«⏰ Пора» отбирает по базе: находит и тех, кто не влез в первую страницу.

    Колонка грузится свежими сверху, а просроченное напоминание как раз у
    давних карточек. Экран отбирал загруженное и отвечал «не подходит под
    отбор» — то есть «никому не пора», когда пора троим.
    """
    from services import mini_app_deals_board as B

    async def body(pool):
        await _seed(pool)
        await pool.execute(
            "INSERT INTO crm_deals(owner_id, title, stage, value, currency, "
            "next_reminder_at, next_reminder_text) "
            "VALUES($1,'Пора звонить','lead',10,'RUB', NOW() - interval '3 days', 'перезвонить'),"
            "      ($1,'Ещё рано','lead',20,'RUB', NOW() + interval '3 days', 'потом'),"
            "      ($1,'Без срока','lead',30,'RUB', NULL, NULL)", ME)
        due = await B.load_board(pool, ME, per_stage=30, main_currency="RUB", due_only=True)
        whole = await B.load_board(pool, ME, per_stage=30, main_currency="RUB")
        return due, whole

    due, whole = _run(_with_db(body))
    titles = sorted(d["title"] for c in due["columns"] for d in c["deals"])
    assert titles == ["Пора звонить"], "в отборе только наступивший срок"
    assert due["due_only"] is True and due["due_total"] >= 1
    # Число на чипе видно и без включённого отбора — иначе в него незачем жать.
    assert whole["due_total"] == due["due_total"]
    lead = next(c for c in due["columns"] if c["stage"] == "lead")
    assert lead["deal_count"] == 1 and lead["deals_has_more"] is False, \
        "в колонке под отбором стоит число отобранных"
    # Без отбора на доске лежат и остальные сделки засева.
    all_titles = [d["title"] for c in whole["columns"] for d in c["deals"]]
    assert {"Без срока", "Ещё рано", "Пора звонить"} <= set(all_titles)
    assert len(all_titles) > 3


def test_итоги_и_доска_считают_одинаково_кому_пора():
    """Число в «Итогах» обязано сходиться с чипом «⏰ Пора» на доске.

    Карточка «Итогов» строится теми же кусками WHERE, что и доска
    (services/mini_app_dashboard.py, блок reminders_due). Если они разойдутся,
    владелец увидит в сводке одно число, а на доске другое — и перестанет
    верить обоим (docs/INTENT.md, пункты 6, 8).
    """
    from services import mini_app_deals_board as B

    async def body(pool):
        await _seed(pool)
        await pool.execute(
            "INSERT INTO crm_deals(owner_id, title, stage, value, currency, "
            "next_reminder_at, next_reminder_text) "
            "VALUES($1,'Пора звонить','lead',10,'RUB', NOW() - interval '3 days', 'перезвонить'),"
            "      ($1,'Ещё рано','lead',20,'RUB', NOW() + interval '3 days', 'потом')", ME)
        board = await B.load_board(pool, ME, per_stage=30, main_currency="RUB")
        # Ровно те же два запроса, что в блоке «Итогов».
        cards = await pool.fetchval(
            f"SELECT COUNT(*) FROM contact_crm cc "
            f" JOIN unified_contacts uc "
            f"   ON uc.id = cc.contact_id AND uc.owner_id = cc.owner_id "
            f" WHERE cc.owner_id=$1 AND {B.DUE_CARDS_WHERE}", ME)
        deals = await pool.fetchval(
            f"SELECT COUNT(*) FROM crm_deals d "
            f" WHERE d.owner_id=$1 AND {B.DUE_DEALS_WHERE}", ME)
        return board, int(cards), int(deals)

    board, cards, deals = _run(_with_db(body))
    assert deals >= 1, "наступивший срок у сделки обязан найтись"
    assert cards + deals == board["due_total"], \
        "сводка и доска считают одно и то же множество"
