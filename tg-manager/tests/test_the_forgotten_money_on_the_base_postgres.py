"""«Забытые деньги» — на НАСТОЯЩЕМ Postgres: чей вопрос, какой ответ, что уйдёт.

Заглушка не покажет главного: вопрос клиента лежит зашифрованным и
расшифровывается для владельца этих строк, чужой вопрос в список не
попадает, а убранный клиент второй раз не убирается.
"""
from __future__ import annotations

import asyncio
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(
    not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")

_OWNER, _OTHER = 990_557_601, 990_557_602


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


async def _pool():
    import asyncpg
    pool = await asyncpg.create_pool(DSN, min_size=1, max_size=3)
    await pool.execute(
        "DELETE FROM sales_forgotten WHERE owner_id = ANY($1::bigint[])",
        [_OWNER, _OTHER])
    return pool


async def _lead(pool, owner, name, ask):
    from services.token_vault import encrypt_plaintext_token as encrypt
    return await pool.fetchval(
        "INSERT INTO sales_forgotten(owner_id, peer_id, name, ask_enc, asked_at, status) "
        "VALUES($1, $2, $3, $4, now() - INTERVAL '2 days', 'new') RETURNING id",
        owner, 7_700_000 + len(name), name, encrypt(ask))


def test_список_отдаёт_расшифрованный_вопрос_и_готовый_ответ():
    from services import sales_forgotten as sf

    async def body():
        pool = await _pool()
        try:
            await _lead(pool, _OWNER, "Пётр", "сколько стоит доставка?")
            rows = await sf.pending(pool, _OWNER)
            assert len(rows) == 1
            assert rows[0]["ask"] == "сколько стоит доставка?"
            assert rows[0]["name"] == "Пётр"
            assert rows[0]["reply"], "ответ должен быть готов заранее"
            assert rows[0]["ago"], "видно, когда спрашивали"
        finally:
            await pool.close()

    _run(body())


def test_чужой_вопрос_в_список_не_попадает():
    from services import sales_forgotten as sf

    async def body():
        pool = await _pool()
        try:
            await _lead(pool, _OTHER, "Чужой", "почём?")
            assert await sf.pending(pool, _OWNER) == []
        finally:
            await pool.close()

    _run(body())


def test_убранный_клиент_второй_раз_не_убирается():
    from services import sales_forgotten as sf

    async def body():
        pool = await _pool()
        try:
            lead_id = await _lead(pool, _OWNER, "Анна", "цена какая")
            assert await sf.mark(pool, _OWNER, lead_id, "skipped") is True
            assert await sf.mark(pool, _OWNER, lead_id, "skipped") is False
            assert await sf.pending(pool, _OWNER) == []
        finally:
            await pool.close()

    _run(body())


def test_чужой_клиент_не_убирается_владельцем():
    from services import sales_forgotten as sf

    async def body():
        pool = await _pool()
        try:
            lead_id = await _lead(pool, _OTHER, "Чужая", "сколько стоит")
            assert await sf.mark(pool, _OWNER, lead_id, "skipped") is False
        finally:
            await pool.close()

    _run(body())
