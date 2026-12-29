"""Разбор причин проигрыша сходится с тем, что лежит в базе.

Весь смысл разбора в SQL: он складывает две системы сделок через UNION ALL,
считает за период по updated_at и не прячет строки без причины. На заглушке
это не проверить — там сверяется текст запроса, а не его результат. Здесь
сеются и простые сделки, и карточки воронки, свои и чужие, со свежими и
старыми датами, и проверяется, что сумма разбора равна числу проигранных.
"""
from __future__ import annotations

import asyncio
import os
import uuid

import pytest

from services import crm_loss_reasons as L

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(not DSN, reason="нужен живой Postgres: INFRAGRAM_TEST_DSN")

ME, OTHER = 7412345678, 555

_SCHEMA = [
    """CREATE TABLE unified_contacts(id uuid PRIMARY KEY, owner_id bigint NOT NULL,
           display_name text)""",
    """CREATE TABLE contact_crm(id serial PRIMARY KEY, owner_id bigint NOT NULL,
           contact_id uuid NOT NULL, stage text, lost_reason text,
           updated_at timestamptz DEFAULT now())""",
    """CREATE TABLE crm_deals(id serial PRIMARY KEY, owner_id bigint NOT NULL,
           title text NOT NULL, stage text NOT NULL DEFAULT 'lead',
           lost_reason text, created_at timestamptz NOT NULL DEFAULT now(),
           updated_at timestamptz NOT NULL DEFAULT now())""",
]


def _run(coro):
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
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
    name = "loss_" + uuid.uuid4().hex[:10]
    admin = await asyncpg.connect(DSN)
    await admin.execute(f'CREATE DATABASE "{name}"')
    pool = None
    try:
        pool = await asyncpg.create_pool(_db(name), min_size=1, max_size=2)
        for ddl in _SCHEMA:
            await pool.execute(ddl)
        return await body(pool)
    finally:
        if pool is not None:
            await pool.close()
        await admin.execute(f'DROP DATABASE IF EXISTS "{name}"')
        await admin.close()


async def _seed(pool):
    cid = uuid.uuid4()
    await pool.execute(
        "INSERT INTO unified_contacts(id, owner_id, display_name) VALUES($1,$2,'Анна')",
        cid, ME)
    await pool.execute(
        "INSERT INTO crm_deals(owner_id, title, stage, lost_reason) "
        "VALUES($1,'Трубы','lost','Дорого'),($1,'Болты','lost','Дорого'),"
        "($1,'Гайки','lost',NULL),($1,'Краска','won','Дорого')", ME)
    # Старая потеря за пределами периода — в разбор не идёт.
    await pool.execute(
        "INSERT INTO crm_deals(owner_id, title, stage, lost_reason, updated_at) "
        "VALUES($1,'Прошлый год','lost','Выбрали другого', NOW() - INTERVAL '400 days')",
        ME)
    # Чужая потеря.
    await pool.execute(
        "INSERT INTO crm_deals(owner_id, title, stage, lost_reason) "
        "VALUES($1,'Чужая','lost','Дорого')", OTHER)
    # Карточка воронки тоже проиграна — разбор обязан её учесть.
    await pool.execute(
        "INSERT INTO contact_crm(owner_id, contact_id, stage, lost_reason) "
        "VALUES($1,$2,'lost','Не сейчас')", ME, cid)
    return cid


def test_разбор_сходится_с_базой():
    async def body(pool):
        await _seed(pool)
        res = await L.breakdown(pool, ME, 90)
        # 3 простые потери (одна без причины) + 1 карточка = 4.
        assert res["lost_total"] == 4, res
        assert res["named"] == 3, res
        assert sum(i["count"] for i in res["items"]) == res["lost_total"]
        by = {i["reason"]: i["count"] for i in res["items"]}
        assert by["Дорого"] == 2 and by["Не сейчас"] == 1
        assert by[""] == 1, "строка без причины пропала из разбора"
        # Чужая, выигранная и прошлогодняя в разбор не попали.
        assert "Выбрали другого" not in by

    _run(_with_db(body))


def test_запись_причины_и_её_границы():
    async def body(pool):
        cid = await _seed(pool)
        did = await pool.fetchval(
            "SELECT id FROM crm_deals WHERE owner_id=$1 AND stage='lost' "
            "AND lost_reason IS NULL", ME)
        assert await L.save(pool, ME, "d", did, "  Перестал   отвечать ") is True
        assert await pool.fetchval(
            "SELECT lost_reason FROM crm_deals WHERE id=$1", did) == "Перестал отвечать"

        # Выигранной причину не пишем.
        won = await pool.fetchval(
            "SELECT id FROM crm_deals WHERE owner_id=$1 AND stage='won'", ME)
        assert await L.save(pool, ME, "d", won, "Дорого") is False

        # Чужую не трогаем.
        alien = await pool.fetchval(
            "SELECT id FROM crm_deals WHERE owner_id=$1", OTHER)
        assert await L.save(pool, ME, "d", alien, "Чужое") is False
        assert await pool.fetchval(
            "SELECT lost_reason FROM crm_deals WHERE id=$1", alien) == "Дорого"

        # Карточка воронки — по контакту.
        assert await L.save_for_contact(pool, ME, str(cid), "Дорого") is True
        assert await pool.fetchval(
            "SELECT lost_reason FROM contact_crm WHERE contact_id=$1", cid) == "Дорого"
        assert await L.save_for_contact(pool, OTHER, str(cid), "Чужое") is False

    _run(_with_db(body))


def test_сводка_и_доска_считают_одинаково():
    """Недельная сводка и разбор на доске обязаны сойтись числом причин.

    У сводки свой запрос (он ещё подбирает старые заметки журнала), и именно
    поэтому его надо сверить с разбором на живой базе: одна потеря, у которой
    есть и колонка, и заметка, не должна посчитаться дважды.
    """
    async def body(pool):
        await pool.execute(
            """CREATE TABLE contact_crm_activity(id serial PRIMARY KEY,
                   owner_id bigint NOT NULL, contact_id uuid NOT NULL,
                   description text, created_at timestamptz DEFAULT now())""")
        cid = await _seed(pool)
        # У этой карточки есть и колонка, и заметка — классический двойной счёт.
        await pool.execute(
            "INSERT INTO contact_crm_activity(owner_id, contact_id, description) "
            "VALUES($1,$2,'Проиграно: Не сейчас')", ME, cid)
        # А это старая потеря: заметка есть, колонки нет.
        old = uuid.uuid4()
        await pool.execute(
            "INSERT INTO unified_contacts(id, owner_id, display_name) VALUES($1,$2,'Старый')",
            old, ME)
        await pool.execute(
            "INSERT INTO contact_crm(owner_id, contact_id, stage) VALUES($1,$2,'lost')",
            ME, old)
        await pool.execute(
            "INSERT INTO contact_crm_activity(owner_id, contact_id, description) "
            "VALUES($1,$2,'Проиграно: Выбрали другого')", ME, old)

        weekly = dict(await L.weekly_reasons(pool, ME, 7))
        assert weekly.get("Не сейчас") == 1, (
            f"потеря с колонкой и заметкой посчиталась дважды: {weekly}")
        assert weekly.get("Выбрали другого") == 1, (
            f"старая потеря без колонки потерялась: {weekly}")
        assert weekly.get("Дорого") == 2, weekly

        # Разбор на доске считает по колонке: заметок он не знает и знать не
        # должен — зато названные им причины обязаны быть и у сводки.
        board = await L.breakdown(pool, ME, 7)
        named = {i["reason"]: i["count"] for i in board["items"] if i["reason"]}
        for reason, n in named.items():
            assert weekly.get(reason) == n, (
                f"«{reason}»: доска {n}, сводка {weekly.get(reason)}")

    _run(_with_db(body))
