"""Очередь задержанных отчётов на НАСТОЯЩЕМ Postgres. СИНТЕТИКА.

Что считается только своё и что возраст старейшей строки считается по
`created_at`, видно лишь на живых строках.
"""
from __future__ import annotations

import asyncio
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(not DSN, reason="нужен живой Postgres")

_ME = 990_997_971
_OTHER = 990_997_972


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


async def _clean(pool):
    await pool.execute(
        "DELETE FROM notification_outbox WHERE user_id = ANY($1::bigint[])",
        [_ME, _OTHER])


async def _wait(pool, user, *, topic="Синтет-отчёт", hours_ago=0, attempts=1,
                err="Telegram не принял"):
    await pool.execute(
        "INSERT INTO notification_outbox(user_id, pref, text, attempts,"
        " last_error, created_at, next_attempt_at, topic)"
        " VALUES($1,'op_report','Синтетический текст',$2,$3,"
        " now() - make_interval(hours => $4), now(), $5)",
        int(user), int(attempts), err, int(hours_ago), topic)


def test_schitaetsya_tolko_svoe():
    async def body():
        import asyncpg
        from services import notify_outbox as nb
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        try:
            await _clean(pool)
            await _wait(pool, _ME, hours_ago=2)
            await _wait(pool, _OTHER, hours_ago=5)
            d = await nb.waiting_for(pool, _ME)
            assert d["waiting"] == 1, d
            assert 7000 <= d["oldest_age_s"] <= 7400, d
            assert "Отчётов ждёт отправки: 1" in d["words"]
            assert len(d["rows"]) == 1
            assert d["rows"][0]["last_error"] == "Telegram не принял"
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_pustaya_ochered_molchit():
    async def body():
        import asyncpg
        from services import notify_outbox as nb
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        try:
            await _clean(pool)
            d = await nb.waiting_for(pool, _ME)
            assert d["waiting"] == 0 and d["words"] == "", d
            assert d["rows"] == []
        finally:
            await pool.close()

    _run(body())


def test_na_ekran_uhodit_ne_bolshe_desyati_strok():
    async def body():
        import asyncpg
        from services import notify_outbox as nb
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        try:
            await _clean(pool)
            for i in range(13):
                await _wait(pool, _ME, topic=f"Синтет-{i}", hours_ago=i)
            d = await nb.waiting_for(pool, _ME)
            assert d["waiting"] == 13, "счёт по ВСЕЙ очереди"
            assert len(d["rows"]) == 10, "а строк на экран — десять"
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())
