"""Очередь постов Instagram агента на НАСТОЯЩЕМ Postgres (schema_v793).

Девять постов знакомства заводятся один раз, повтор не плодит строк, карточка
находится по своему коду. КАК ЗАПУСТИТЬ — см. tests/test_invite_e2e_postgres.py.
"""
from __future__ import annotations

import asyncio
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(
    not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN"
)


def test_seed_is_idempotent_and_cards_resolve():
    import asyncpg

    from services import platform_instagram as pi

    async def _go():
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        try:
            await pool.execute("DELETE FROM platform_ig_posts WHERE slug LIKE 'seed:%'")
            first = await pi.ensure_seed(pool)
            second = await pi.ensure_seed(pool)
            key = await pool.fetchval(
                "SELECT key FROM platform_ig_posts WHERE slug='seed:intro'")
            title = await pool.fetchval("SELECT title FROM platform_ig_posts WHERE key=$1", key)
            head = await pool.fetchrow(
                "SELECT slug FROM platform_ig_posts WHERE status='pending' "
                "ORDER BY position, id LIMIT 1")
        finally:
            await pool.execute("DELETE FROM platform_ig_posts WHERE slug LIKE 'seed:%'")
            await pool.close()
        return first, second, key, title, head

    first, second, key, title, head = asyncio.run(_go())
    assert (first, second) == (9, 0)
    assert len(key) == 16 and title == "Я ИИ-агент Infragram"
    assert head["slug"] == "seed:intro"
