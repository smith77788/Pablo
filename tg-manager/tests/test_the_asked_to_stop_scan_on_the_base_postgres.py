"""Поиск просивших не писать среди получателей — на настоящей базе.

Запрос сводит два источника переписки, в каждом берёт ПОСЛЕДНЮЮ реплику
человека и отбирает по массиву получателей. Сверка текста запроса не проверяет
ни синтаксиса, ни того, что взята именно последняя реплика.
"""
from __future__ import annotations

import asyncio
import os
import uuid

import pytest

from services import refusal_words as rw

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(not DSN, reason="нужен живой Postgres: INFRAGRAM_TEST_DSN")

ME, OTHER = 7412345678, 555

_SCHEMA = """
CREATE TABLE inbox_messages (
    id BIGSERIAL PRIMARY KEY, owner_id BIGINT NOT NULL, account_id BIGINT NOT NULL,
    peer_user_id BIGINT NOT NULL, text_enc TEXT,
    msg_id BIGINT NOT NULL DEFAULT 1,
    msg_date TIMESTAMPTZ NOT NULL DEFAULT now());
CREATE TABLE vault_messages (
    id BIGSERIAL PRIMARY KEY, owner_id BIGINT NOT NULL, chat_id BIGINT NOT NULL,
    msg_id BIGINT NOT NULL DEFAULT 1, direction TEXT NOT NULL DEFAULT 'in',
    text_enc TEXT, is_deleted BOOLEAN NOT NULL DEFAULT FALSE,
    msg_date TIMESTAMPTZ, created_at TIMESTAMPTZ NOT NULL DEFAULT now());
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
    name = "stopscan_" + uuid.uuid4().hex[:10]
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


async def _in(pool, owner, peer, text, days_ago=1):
    await pool.execute(
        "INSERT INTO inbox_messages(owner_id, account_id, peer_user_id, text_enc, msg_date) "
        "VALUES($1,1,$2,$3, now() - ($4::int * interval '1 day'))",
        owner, peer, text, days_ago)


async def _vault(pool, owner, chat, text, direction="in", days_ago=1, deleted=False):
    await pool.execute(
        "INSERT INTO vault_messages(owner_id, chat_id, text_enc, direction, is_deleted, msg_date) "
        "VALUES($1,$2,$3,$4,$5, now() - ($6::int * interval '1 day'))",
        owner, chat, text, direction, deleted, days_ago)


@pytest.fixture(autouse=True)
def _plain(monkeypatch):
    # В базе текст зашифрован; здесь кладём его как есть и расшифровку
    # подменяем — проверяем запрос, а не хранилище ключей.
    monkeypatch.setattr("services.unified_inbox._decrypt", lambda x: x or "")


def test_берут_последнюю_реплику_человека():
    async def body(pool):
        # Сначала просил не писать, потом сам вернулся с вопросом — не отказ.
        await _in(pool, ME, 101, "больше не пишите", days_ago=5)
        await _in(pool, ME, 101, "а сколько стоит?", days_ago=1)
        # А этот просил последним — отказ.
        await _in(pool, ME, 102, "здравствуйте", days_ago=5)
        await _in(pool, ME, 102, "не пишите мне больше", days_ago=1)
        got = await rw.among_peers(pool, ME, [101, 102])
        assert got["ids"] == [102], got
    _run(_with_db(body))


def test_чужая_переписка_и_наши_реплики_не_считаются():
    async def body(pool):
        await _in(pool, OTHER, 201, "не пишите мне", days_ago=1)       # чужой владелец
        await _vault(pool, ME, 202, "стоп", direction="out")           # наша реплика
        await _vault(pool, ME, 203, "стоп", deleted=True)              # удалённое
        await _vault(pool, ME, 204, "отписаться")                      # настоящий отказ
        got = await rw.among_peers(pool, ME, [201, 202, 203, 204])
        assert got["ids"] == [204], got
    _run(_with_db(body))


def test_старая_просьба_за_окном_не_всплывает():
    async def body(pool):
        await _in(pool, ME, 301, "больше не пишите", days_ago=rw.SCAN_DAYS + 10)
        got = await rw.among_peers(pool, ME, [301])
        assert got["ids"] == [], "за окном просмотра просьбы уже нет"
    _run(_with_db(body))
