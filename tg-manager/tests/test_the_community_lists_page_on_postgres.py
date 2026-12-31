"""Страницы списков сообщества на НАСТОЯЩЕМ Postgres.

Проверяем на живой базе: вторая страница другая, итог считает ВСЕ строки, а не
показанные, поиск сужает и строки, и итог. ДАННЫЕ СИНТЕТИЧЕСКИЕ.

Замыслы 1, 8 и 12 docs/INTENT.md.
"""
from __future__ import annotations

import asyncio
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(not DSN, reason="нужен живой Postgres")

_OWNER = 990_998_060
# Идентификаторы сообществ выдаёт база: на cb_* висит внешний ключ.
_CID = 0
_OTHER = 0


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


async def _clean(pool):
    for cid in (_CID, _OTHER):
        if not cid:
            continue
        await pool.execute("DELETE FROM cb_kb_articles WHERE community_id=$1", cid)
        await pool.execute("DELETE FROM cb_companies WHERE community_id=$1", cid)
        await pool.execute("DELETE FROM cb_events WHERE community_id=$1", cid)


async def _ensure(pool):
    """Два сообщества владельца: своё и соседнее."""
    global _CID, _OTHER
    await _clean(pool)
    await pool.execute("DELETE FROM cb_communities WHERE owner_id=$1", _OWNER)
    _CID = await pool.fetchval(
        "INSERT INTO cb_communities(owner_id, tg_chat_id, title) "
        "VALUES($1,$2,'Своё') RETURNING id", _OWNER, -1_009_990_061)
    _OTHER = await pool.fetchval(
        "INSERT INTO cb_communities(owner_id, tg_chat_id, title) "
        "VALUES($1,$2,'Соседнее') RETURNING id", _OWNER, -1_009_990_062)


async def _seed(pool, n: int = 7):
    await _ensure(pool)
    for i in range(n):
        await pool.execute(
            "INSERT INTO cb_kb_articles(community_id, title, body) "
            "VALUES($1,$2,$3)", _CID, f"Статья {i:02d}", "тело статьи")
        await pool.execute(
            "INSERT INTO cb_companies(community_id, name, category, description) "
            "VALUES($1,$2,$3,$4)", _CID, f"Компания {i:02d}", "разработка", "опис")
        await pool.execute(
            "INSERT INTO cb_events(community_id, kind, title) "
            "VALUES($1,'poll',$2)", _CID, f"Опрос {i:02d}")
    # Чужое сообщество: в итог попадать не должно.
    await pool.execute(
        "INSERT INTO cb_kb_articles(community_id, title, body) "
        "VALUES($1,'ЧУЖАЯ','тело')", _OTHER)


def test_stranitsy_raznye_a_itog_schitaet_vse():
    import asyncpg
    from services import community_society as soc

    async def go():
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        try:
            await _seed(pool)
            out = {}
            for name, call in (
                ("kb", lambda **kw: soc.kb_list(pool, _CID, **kw)),
                ("co", lambda **kw: soc.list_companies(pool, _CID, **kw)),
                ("ev", lambda **kw: soc.event_list(pool, _CID, **kw)),
            ):
                first = await call(limit=3, offset=0)
                second = await call(limit=3, offset=3)
                out[name] = (first, second)
            await _clean(pool)
            await pool.execute(
                "DELETE FROM cb_communities WHERE owner_id=$1", _OWNER)
            return out
        finally:
            await pool.close()

    res = _run(go())
    for name, (first, second) in res.items():
        assert first["total"] == 7, (name, first["total"])
        assert len(first["items"]) == 3 and len(second["items"]) == 3, name
        ids = {r["id"] for r in first["items"]}
        assert not ids & {r["id"] for r in second["items"]}, (
            f"{name}: вторая страница повторяет первую")
        assert "ЧУЖАЯ" not in str(first["items"]), name


def test_poisk_suzhaet_i_stroki_i_itog():
    import asyncpg
    from services import community_society as soc

    async def go():
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        try:
            await _seed(pool)
            kb = await soc.kb_list(pool, _CID, q="статья 03", limit=50)
            co = await soc.list_companies(pool, _CID, "компания 04", limit=50)
            await _clean(pool)
            return kb, co
        finally:
            await pool.close()

    kb, co = _run(go())
    assert kb["total"] == 1 and len(kb["items"]) == 1, kb
    assert co["total"] == 1 and len(co["items"]) == 1, co


def test_predel_stranitsy_ne_obkhoditsya():
    import asyncpg
    from services import community_society as soc

    async def go():
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        try:
            await _seed(pool, n=3)
            data = await soc.kb_list(pool, _CID, limit=100_000)
            await _clean(pool)
            return data
        finally:
            await pool.close()

    d = _run(go())
    assert d["total"] == 3 and len(d["items"]) == 3
