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


def test_a_failed_attempt_takes_its_slot():
    """Прод-разбор 02.01.2027: неудачная попытка не занимала окно, и при стойкой
    ошибке (токен, адрес картинки) каждый десятиминутный такт сжигал следующий
    пост — девять постов знакомства уходили в failed за полтора часа."""
    from datetime import datetime, timezone

    import asyncpg

    from services import platform_agent
    from services import platform_instagram as pi

    tz = platform_agent._local_tz()
    local_now = datetime.now(timezone.utc).astimezone(tz)
    if local_now.hour < pi.SLOTS_LOCAL[0] + 1:
        pytest.skip("окно публикации сегодня ещё не открылось")
    now = datetime.now(timezone.utc)

    async def _go():
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        try:
            await pool.execute("DELETE FROM platform_ig_posts WHERE slug LIKE 'test-slot:%'")
            free = await pi._slot_now(pool, now)
            await pool.execute(
                "INSERT INTO platform_ig_posts(slug, key, title, caption, position, status, "
                "published_at, error) VALUES('test-slot:1', $1, 't', 'c', 1, 'failed', $2, 'x')",
                "ab" * 8, now)
            taken = await pi._slot_now(pool, now)
        finally:
            await pool.execute("DELETE FROM platform_ig_posts WHERE slug LIKE 'test-slot:%'")
            await pool.close()
        return free, taken

    free, taken = asyncio.run(_go())
    if free is None:
        pytest.skip("окно уже занято настоящим постом в этой базе")
    assert taken is None
