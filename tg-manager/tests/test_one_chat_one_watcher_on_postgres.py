"""Защита от второго перехвата того же чата — на живом Postgres.

ДАННЫЕ СИНТЕТИЧЕСКИЕ. Замыслы 2, 8, 10.
"""
from __future__ import annotations

import asyncio
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(not DSN, reason="нужен живой Postgres")

_OWNER = 990_998_921
_ACC = 990_998_922
_ACC2 = 990_998_923


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def test_vtoroy_perehvat_togo_zhe_chata_ne_zavoditsya():
    import asyncpg

    from services import keyword_watcher as kw

    async def go():
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=3)
        try:
            await pool.execute("DELETE FROM keyword_watchers WHERE owner_id=$1", _OWNER)
            first = await kw.create_watcher(pool, _OWNER, _ACC, "@Чат", "цена, сколько стоит",
                                            chat_title="Чат")
            again = None
            try:
                await kw.create_watcher(pool, _OWNER, _ACC, "https://t.me/чат/", "доставка")
            except kw.WatcherExists as exc:
                again = exc
            # Другой аккаунт в том же чате — это другой перехват, он разрешён.
            other = await kw.create_watcher(pool, _OWNER, _ACC2, "@чат", "цена")
            # Два быстрых нажатия подряд: дубля быть не должно даже в гонке.
            race = await asyncio.gather(
                kw.create_watcher(pool, _OWNER, _ACC, "@второй", "раз"),
                kw.create_watcher(pool, _OWNER, _ACC, "@второй", "раз"),
                return_exceptions=True)
            n = await pool.fetchval(
                "SELECT COUNT(*) FROM keyword_watchers WHERE owner_id=$1 AND account_id=$2",
                _OWNER, _ACC)
            await pool.execute("DELETE FROM keyword_watchers WHERE owner_id=$1", _OWNER)
            return first, again, other, race, int(n)
        finally:
            await pool.close()

    first, again, other, race, n = _run(go())
    assert first and other and other != first
    assert again is not None, "второй перехват того же чата завёлся молча"
    # Отказ несёт выход: id существующего перехвата и его слова.
    assert again.watcher_id == first
    assert again.keywords == ["цена", "сколько стоит"], again.keywords
    assert again.chat_title == "Чат"
    made = [r for r in race if isinstance(r, int)]
    dups = [r for r in race if isinstance(r, Exception)]
    assert len(made) == 1 and len(dups) == 1 and isinstance(dups[0], ValueError), race
    # Всего у аккаунта два перехвата: «@Чат» и «@второй», без дублей.
    assert n == 2, n
