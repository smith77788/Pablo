"""Отзыв по сделке — на НАСТОЯЩЕМ Postgres: один раз звёзды, потом текст.

Правило «звёзды ставятся один раз, текст дописывается позже» держится на
`ON CONFLICT (order_id, author_tg) DO NOTHING` и на `UPDATE ... RETURNING`:
на заглушке этого не проверить, а цена ошибки — чужая оценка, переписанная
задним числом.
"""
from __future__ import annotations

import asyncio
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(
    not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")

_OWNER = 990_771_401
_BUYER = 990_771_402
_SELLER = 990_771_403
_STRANGER = 990_771_404


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


async def _pool():
    import asyncpg
    pool = await asyncpg.create_pool(DSN, min_size=1, max_size=3)
    await _clean(pool)
    return pool


async def _clean(pool):
    await pool.execute(
        "DELETE FROM cb_reviews WHERE author_tg = ANY($1::bigint[])",
        [_BUYER, _SELLER, _STRANGER])
    await pool.execute(
        "DELETE FROM cb_orders WHERE buyer_tg = ANY($1::bigint[])",
        [_BUYER, _SELLER, _STRANGER])
    await pool.execute("DELETE FROM cb_communities WHERE owner_id=$1", _OWNER)


async def _order(pool, *, status="completed", days_ago=1):
    cid = await pool.fetchval(
        "INSERT INTO cb_communities(owner_id, tg_chat_id, title) "
        "VALUES($1,$2,'Синтетическое сообщество') RETURNING id", _OWNER, -100_771_401)
    oid = await pool.fetchval(
        "INSERT INTO cb_orders(community_id, buyer_tg, seller_tg, title, status, "
        "completed_at) VALUES($1,$2,$3,'Синтетический заказ',$4, "
        "now() - make_interval(days => $5)) RETURNING id",
        cid, _BUYER, _SELLER, status, days_ago)
    return cid, oid


def test_звёзды_ставятся_один_раз_а_текст_дописывается():
    from services import community_exchange as ex

    async def body():
        pool = await _pool()
        try:
            cid, oid = await _order(pool)
            r = await ex.add_review(pool, oid, author_tg=_BUYER, stars=5)
            assert int(r["stars"]) == 5
            assert int(r["target_tg"]) == _SELLER, "оценка уходит второй стороне"
            with pytest.raises(ValueError):
                await ex.add_review(pool, oid, author_tg=_BUYER, stars=1)
            again = await pool.fetchval(
                "SELECT stars FROM cb_reviews WHERE order_id=$1 AND author_tg=$2",
                oid, _BUYER)
            assert int(again) == 5, "вторая оценка не должна переписывать первую"
            upd = await ex.add_review(pool, oid, author_tg=_BUYER, body="Всё в срок")
            assert upd["body"] == "Всё в срок"
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_посторонний_отзыв_не_запишет():
    from services import community_exchange as ex

    async def body():
        pool = await _pool()
        try:
            cid, oid = await _order(pool)
            with pytest.raises(ValueError):
                await ex.add_review(pool, oid, author_tg=_STRANGER, stars=5)
            n = await pool.fetchval(
                "SELECT COUNT(*) FROM cb_reviews WHERE order_id=$1", oid)
            assert int(n) == 0
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_после_окна_в_30_дней_запись_отказывает():
    from services import community_exchange as ex

    async def body():
        pool = await _pool()
        try:
            cid, oid = await _order(pool, days_ago=31)
            with pytest.raises(ValueError) as e:
                await ex.add_review(pool, oid, author_tg=_BUYER, stars=5)
            assert str(ex.REVIEW_WINDOW_DAYS) in str(e.value)
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_право_на_отзыв_совпадает_с_тем_что_разрешит_запись():
    """Экран спрашивает `review_state`; расхождение с записью — та самая ложь."""
    from services import community_exchange as ex

    async def body():
        pool = await _pool()
        try:
            cid, oid = await _order(pool, status="in_progress")
            order = await ex.order_history(pool, cid, oid)
            st = ex.review_state(order, order["reviews"], _BUYER)
            assert not st["can_stars"]
            with pytest.raises(ValueError):
                await ex.add_review(pool, oid, author_tg=_BUYER, stars=5)
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())
