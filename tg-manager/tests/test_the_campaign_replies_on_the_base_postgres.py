"""Процент ответов на рассылку — на настоящей базе.

Запрос сводит три таблицы (журнал кампании, кампании, инбокс) и два окна —
окно ответа и охват сбора входящих. Сверка текста запроса не проверяет ни
синтаксиса, ни того, что чужие ответы не попадают в наш процент.
"""
from __future__ import annotations

import asyncio
import os
import uuid

import pytest

from services import campaign_replies as cr

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(not DSN, reason="нужен живой Postgres: INFRAGRAM_TEST_DSN")

ME, OTHER = 7412345678, 555

_SCHEMA = """
CREATE TABLE dm_campaigns (
    id BIGSERIAL PRIMARY KEY,
    owner_id BIGINT NOT NULL,
    name TEXT
);
CREATE TABLE dm_campaign_log (
    id BIGSERIAL PRIMARY KEY,
    campaign_id BIGINT NOT NULL,
    account_id BIGINT,
    tg_user_id BIGINT NOT NULL,
    status TEXT DEFAULT 'sent',
    username TEXT,
    error_msg TEXT,
    variant SMALLINT,
    sent_at TIMESTAMPTZ DEFAULT now()
);
CREATE TABLE inbox_messages (
    id BIGSERIAL PRIMARY KEY,
    owner_id BIGINT NOT NULL,
    account_id BIGINT NOT NULL,
    peer_user_id BIGINT NOT NULL,
    peer_name TEXT,
    msg_id BIGINT NOT NULL DEFAULT 1,
    msg_date TIMESTAMPTZ NOT NULL DEFAULT now()
);
"""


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
    name = "repl_" + uuid.uuid4().hex[:10]
    admin = await asyncpg.connect(DSN)
    await admin.execute(f'CREATE DATABASE "{name}"')
    pool = None
    try:
        pool = await asyncpg.create_pool(_db(name), min_size=1, max_size=2)
        await pool.execute(_SCHEMA)
        return await body(pool)
    finally:
        if pool is not None:
            await pool.close()
        await admin.execute(f'DROP DATABASE IF EXISTS "{name}"')
        await admin.close()


async def _campaign(pool, owner):
    return await pool.fetchval(
        "INSERT INTO dm_campaigns(owner_id, name) VALUES($1,'Рассылка') RETURNING id", owner)


async def _sent(pool, cid, acc, user, status="sent", days_ago=1, variant=None):
    await pool.execute(
        "INSERT INTO dm_campaign_log(campaign_id, account_id, tg_user_id, status, "
        "variant, sent_at) "
        "VALUES($1,$2,$3,$4,$5, now() - ($6::int * interval '1 day'))",
        cid, acc, user, status, variant, days_ago)


async def _incoming(pool, owner, acc, user, days_ago=0):
    await pool.execute(
        "INSERT INTO inbox_messages(owner_id, account_id, peer_user_id, msg_date) "
        "VALUES($1,$2,$3, now() - ($4::int * interval '1 day'))",
        owner, acc, user, days_ago)


def test_ответом_считают_входящее_после_отправки_и_в_окне():
    async def body(pool):
        cid = await _campaign(pool, ME)
        for i in range(30):
            await _sent(pool, cid, 1, 1000 + i, days_ago=1)
        # Десять ответили сегодня, один написал ДО рассылки — это не ответ.
        for i in range(10):
            await _incoming(pool, ME, 1, 1000 + i, days_ago=0)
        await _incoming(pool, ME, 1, 1029, days_ago=5)
        got = await cr.for_campaign(pool, ME, cid)
        assert got["sent"] == 30 and got["unknown"] == 0
        assert got["replied"] == 10, "входящее до отправки ответом не считается"
        assert got["share"] == 33.3
    _run(_with_db(body))


def test_старый_ответ_за_окном_не_считается():
    async def body(pool):
        cid = await _campaign(pool, ME)
        await _sent(pool, cid, 1, 1, days_ago=30)
        await _incoming(pool, ME, 1, 1, days_ago=1)   # через 29 дней — не ответ
        await _incoming(pool, ME, 1, 2, days_ago=0)
        got = await cr.for_campaign(pool, ME, cid)
        assert got["replied"] == 0, "окно ответа 14 дней"
    _run(_with_db(body))


def test_аккаунт_без_сбора_входящих_уходит_в_неизвестные():
    async def body(pool):
        cid = await _campaign(pool, ME)
        for i in range(20):
            await _sent(pool, cid, 1, 1000 + i)
        for i in range(20):
            await _sent(pool, cid, 2, 2000 + i)       # с этого аккаунта входящих нет
        for i in range(5):
            await _incoming(pool, ME, 1, 1000 + i)
        got = await cr.for_campaign(pool, ME, cid)
        assert got["unknown"] == 20 and got["measured"] == 20
        assert got["replied"] == 5 and got["share"] == 25.0
        assert "неизвестен" in got["note"]
    _run(_with_db(body))


def test_чужие_ответы_и_чужая_кампания_в_процент_не_попадают():
    async def body(pool):
        mine = await _campaign(pool, ME)
        alien = await _campaign(pool, OTHER)
        await _sent(pool, mine, 1, 1)
        await _sent(pool, alien, 1, 2)
        await _incoming(pool, OTHER, 1, 1)            # ответ пришёл ЧУЖОМУ владельцу
        got = await cr.for_campaign(pool, ME, mine)
        assert got["sent"] == 1 and got["replied"] == 0
        assert (await cr.for_campaign(pool, ME, alien))["sent"] == 0, (
            "чужая кампания должна отдавать нули")
    _run(_with_db(body))


def test_не_дошедшее_ответом_не_мерят():
    async def body(pool):
        cid = await _campaign(pool, ME)
        await _sent(pool, cid, 1, 1, status="failed")
        await _incoming(pool, ME, 1, 1)
        got = await cr.for_campaign(pool, ME, cid)
        assert got["sent"] == 0 and got["note"] == "Отправок ещё не было."
    _run(_with_db(body))


def test_варианты_считаются_каждый_за_себя():
    """Сравнение A/B опирается на эту группировку (services/dm_variants.py)."""
    async def body(pool):
        from services import dm_variants as dv
        cid = await _campaign(pool, ME)
        for i in range(40):
            await _sent(pool, cid, 1, 1000 + i, variant=0)
        for i in range(40):
            await _sent(pool, cid, 1, 2000 + i, variant=1)
        for i in range(20):            # на A отвечают вдвое охотнее
            await _incoming(pool, ME, 1, 1000 + i)
        for i in range(8):
            await _incoming(pool, ME, 1, 2000 + i)
        rows = await cr.by_variant(pool, ME, cid)
        cmp = dv.compare(rows)
        by = {c["variant"]: c for c in cmp}
        assert by[0]["replied"] == 20 and by[1]["replied"] == 8
        assert by[0]["share"] == 50.0 and by[1]["share"] == 20.0
        assert dv.winner(cmp) == 0
        assert dv.verdict(cmp).startswith("Лучше отвечают на вариант A")
    _run(_with_db(body))


def test_старые_отправки_без_номера_идут_первым_вариантом():
    async def body(pool):
        cid = await _campaign(pool, ME)
        await _sent(pool, cid, 1, 1)                 # variant IS NULL
        await _sent(pool, cid, 1, 2, variant=0)
        rows = await cr.by_variant(pool, ME, cid)
        assert len(rows) == 1 and rows[0]["variant"] == 0 and rows[0]["sent"] == 2
    _run(_with_db(body))


def test_молчаливая_кампания_находится_на_базе():
    """Отбор для Итогов ходит в ту же базу и те же окна."""
    async def body(pool):
        mute = await _campaign(pool, ME)
        live = await _campaign(pool, ME)
        for i in range(40):
            await _sent(pool, mute, 1, 1000 + i, days_ago=2)
        for i in range(40):
            await _sent(pool, live, 1, 2000 + i, days_ago=2)
        for i in range(20):
            await _incoming(pool, ME, 1, 2000 + i)
        old = await _campaign(pool, ME)           # старше периода
        for i in range(40):
            await _sent(pool, old, 1, 3000 + i, days_ago=60)
        got = await cr.silent(pool, ME, days=30)
        assert [c["campaign_id"] for c in got] == [mute]
        assert got[0]["measured"] == 40 and got[0]["replied"] == 0
        assert await cr.silent(pool, OTHER, days=30) == []
    _run(_with_db(body))


def test_ответившие_приходят_списком_с_именем_и_вариантом():
    async def body(pool):
        cid = await _campaign(pool, ME)
        await _sent(pool, cid, 1, 101, variant=1, days_ago=2)
        await _sent(pool, cid, 1, 102, days_ago=2)          # не ответил
        await pool.execute(
            "INSERT INTO inbox_messages(owner_id, account_id, peer_user_id, peer_name, "
            "msg_date) VALUES($1,1,101,'Пётр', now())", ME)
        got = await cr.who_replied(pool, ME, cid)
        assert [g["peer_user_id"] for g in got] == [101], "не ответивших в списке быть не должно"
        assert got[0]["name"] == "Пётр" and got[0]["variant"] == 1
        assert got[0]["reply_at"] and got[0]["sent_at"]
        assert await cr.who_replied(pool, OTHER, cid) == [], "чужому владельцу — пусто"
    _run(_with_db(body))


def test_файл_отчёта_собирается_на_базе():
    async def body(pool):
        cid = await _campaign(pool, ME)
        await _sent(pool, cid, 1, 101, variant=0, days_ago=2)
        await _sent(pool, cid, 2, 102, days_ago=2)          # аккаунт без сбора
        await _sent(pool, cid, 1, 103, status="blocked", days_ago=2)
        await pool.execute(
            "INSERT INTO inbox_messages(owner_id, account_id, peer_user_id, peer_name, "
            "msg_date) VALUES($1,1,101,'Пётр', now())", ME)
        rows = await cr.csv_for_campaign(pool, ME, cid)
        by = {r[2]: r for r in rows}
        assert by["101"][7] == "да" and by["101"][0] == "Пётр"
        assert by["102"][7] == "неизвестно", "у аккаунта без сбора ответ неизвестен"
        assert by["103"][7] == "не отправлено"
        assert await cr.csv_for_campaign(pool, OTHER, cid) == []
    _run(_with_db(body))


def test_доли_по_списку_кампаний_считаются_одним_запросом():
    async def body(pool):
        a = await _campaign(pool, ME)
        b = await _campaign(pool, ME)
        alien = await _campaign(pool, OTHER)
        for i in range(40):
            await _sent(pool, a, 1, 1000 + i, days_ago=2)
        for i in range(10):
            await _incoming(pool, ME, 1, 1000 + i)
        for i in range(5):                       # мало — доли быть не должно
            await _sent(pool, b, 1, 2000 + i, days_ago=2)
        await _sent(pool, alien, 1, 3000, days_ago=2)
        got = await cr.for_many(pool, ME, [a, b, alien])
        assert got[a]["share"] == 25.0 and got[a]["measured"] == 40
        assert got[b]["share"] is None, "пять отправок — это не доля"
        assert alien not in got, "чужой кампании в ответе быть не должно"
    _run(_with_db(body))


def test_происхождение_разговора_берёт_последнюю_удачную_отправку():
    """services/campaign_origin: откуда человек пришёл, на настоящей схеме."""
    from services import campaign_origin as co

    async def body(pool):
        first = await _campaign(pool, ME)
        second = await _campaign(pool, ME)
        await _sent(pool, first, 1, 900, days_ago=20, variant=1)
        await _sent(pool, second, 1, 900, days_ago=3, variant=0)
        # Неудачная попытка новее всех — происхождением она не является.
        await _sent(pool, second, 1, 900, status="failed", days_ago=0)
        got = await co.for_peer(pool, ME, 900)
        assert got["campaign_id"] == second, "берём последнюю УДАЧНУЮ"
        assert got["campaigns"] == 2, "два разных касания этого человека"
        assert got["variant"] == "A"

        # Чужая рассылка чужому владельцу в нашу переписку не попадает.
        alien = await _campaign(pool, OTHER)
        await _sent(pool, alien, 1, 901, days_ago=0)
        assert await co.for_peer(pool, ME, 901) is None
        assert await co.for_peer(pool, ME, 404) is None, "нетронутый человек — без строки"
    _run(_with_db(body))


def test_молчащий_аккаунт_виден_на_настоящей_базе():
    """services/account_echo: кому из аккаунтов перестали отвечать."""
    from services import account_echo as ae

    async def body(pool):
        cid = await _campaign(pool, ME)
        # Три живых аккаунта: пишут и получают ответы.
        for acc in (1, 2, 3):
            for i in range(40):
                user = acc * 1000 + i
                await _sent(pool, cid, acc, user, days_ago=2)
                if i < 10:
                    await _incoming(pool, ME, acc, user, days_ago=1)
        # Четвёртый пишет столько же, а ответов нет вовсе. Входящие у него
        # собираются — иначе «ответов нет» значило бы «мы не смотрим».
        for i in range(40):
            await _sent(pool, cid, 4, 4000 + i, days_ago=2)
        await _incoming(pool, ME, 4, 999999, days_ago=6)

        got = await ae.quiet_accounts(pool, ME)
        assert [x["account_id"] for x in got] == [4], got
        assert got[0]["sent"] == 40 and got[0]["replied"] == 0
        assert got[0]["fleet_share"] == 25.0
        # Чужому владельцу этот флот не виден.
        assert await ae.quiet_accounts(pool, OTHER) == []
    _run(_with_db(body))


def test_дожим_берёт_только_молчавших_и_только_измеримых():
    """Список дожима — на настоящей базе.

    Запрос трёхэтажный (журнал, охват сбора входящих, окно ответа), и ошибка
    в нём стоит дорого: второе сообщение человеку, который уже ответил.
    """
    async def body(pool):
        from services import campaign_followup as cf
        cid = await _campaign(pool, ME)
        # Аккаунт 1 — с живым инбоксом: по нему видно, кто ответил.
        for i in range(5):
            await _sent(pool, cid, 1, 1000 + i, days_ago=1)
        await _incoming(pool, ME, 1, 1000, days_ago=0)        # ответил
        await _incoming(pool, ME, 1, 1001, days_ago=20)       # писал ДО рассылки
        # Аккаунт 2 — входящих нет вовсе: «промолчал» про него сказать нельзя.
        await _sent(pool, cid, 2, 2000, days_ago=1)
        # Не дошло — дожимать нечего.
        await _sent(pool, cid, 1, 3000, status="failed", days_ago=1)
        # Чужая кампания того же владельца в список не подмешивается.
        other_cid = await _campaign(pool, ME)
        await _sent(pool, other_cid, 1, 4000, days_ago=1)

        st = await cf.stat(pool, ME, cid)
        assert st == {"silent": 4, "unknown": 1, "replied": 1,
                      "window_days": cf.WINDOW_DAYS}, st
        items = await cf.targets(pool, ME, cid)
        assert [x["user_id"] for x in items] == [1001, 1002, 1003, 1004], items
        assert 1000 not in [x["user_id"] for x in items], "ответивший не дожимается"
        assert 2000 not in [x["user_id"] for x in items], (
            "отправка с аккаунта без сбора входящих — не «промолчал»")
        # Чужой владелец не видит ни счёта, ни списка.
        assert (await cf.stat(pool, OTHER, cid))["silent"] == 0
        assert await cf.targets(pool, OTHER, cid) == []
    _run(_with_db(body))


def test_дожим_не_задваивает_человека_с_двумя_отправками():
    async def body(pool):
        from services import campaign_followup as cf
        cid = await _campaign(pool, ME)
        await _sent(pool, cid, 1, 1000, days_ago=3)
        await _sent(pool, cid, 1, 1000, days_ago=1)
        await _incoming(pool, ME, 1, 999, days_ago=0)   # охват аккаунта есть
        st = await cf.stat(pool, ME, cid)
        assert st["silent"] == 1, "один человек — одна строка дожима"
        assert [x["user_id"] for x in await cf.targets(pool, ME, cid)] == [1000]
    _run(_with_db(body))
