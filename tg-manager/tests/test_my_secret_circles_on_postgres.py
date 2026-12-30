"""Мои круги на НАСТОЯЩЕМ Postgres: чужое и черновики не видны.

Что выборка идёт по автору, что неиспользованный черновик кругом не
считается и что счётчик ответивших берёт только завершённые ответы,
проверяется лишь на живых строках. ДАННЫЕ СИНТЕТИЧЕСКИЕ.
"""
from __future__ import annotations

import asyncio
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(
    not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")

_ME = 990_997_401
_OTHER = 990_997_402
_SEQ = [0]


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


async def _pool():
    import asyncpg
    pool = await asyncpg.create_pool(DSN, min_size=1, max_size=3)
    await _clean(pool)
    return pool


async def _clean(pool):
    await pool.execute(
        "DELETE FROM secret_rounds WHERE creator_id = ANY($1::bigint[])",
        [_ME, _OTHER])


async def _round(pool, creator, *, title, used=True, kind="choice",
                 status="open"):
    _SEQ[0] += 1
    token = f"{_SEQ[0]:012x}"
    return await pool.fetchval(
        "INSERT INTO secret_rounds(token, kind, title, options, creator_id,"
        " status, used_at)"
        " VALUES($1,$2,$3,'[]'::jsonb,$4,$5, CASE WHEN $6 THEN now() END)"
        " RETURNING id",
        token, kind, title, int(creator), status, bool(used))


async def _answer(pool, round_id, user_id, *, done):
    await pool.execute(
        "INSERT INTO secret_answers(round_id, user_id, name, done)"
        " VALUES($1,$2,'Синтетик',$3)", int(round_id), int(user_id), bool(done))


def test_vidny_tolko_svoi_i_tolko_ispolzovannye():
    async def body():
        from services import sales_secret as ss
        pool = await _pool()
        try:
            await _round(pool, _ME, title="Мой круг")
            await _round(pool, _ME, title="Черновик меню", used=False)
            await _round(pool, _OTHER, title="Чужой круг")
            rows = await ss.mine(pool, _ME)
            titles = [r["title"] for r in rows]
            assert titles == ["Мой круг"], titles
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_schetchik_beret_tolko_zavershennye_otvety():
    async def body():
        from services import sales_secret as ss
        pool = await _pool()
        try:
            rid = await _round(pool, _ME, title="Счёт ответов")
            await _answer(pool, rid, 1, done=True)
            await _answer(pool, rid, 2, done=True)
            await _answer(pool, rid, 3, done=False)
            row = (await ss.mine(pool, _ME))[0]
            assert row["answered"] == 2, "незавершённый ответ не считается"
            assert row["enough"] is False, "итог — от трёх ответов"
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_v_tainom_kruge_schitayutsya_vse_voshedshie():
    async def body():
        from services import sales_secret as ss
        pool = await _pool()
        try:
            rid = await _round(pool, _ME, title="Тайный", kind="match")
            await _answer(pool, rid, 1, done=False)
            await _answer(pool, rid, 2, done=False)
            row = (await ss.mine(pool, _ME))[0]
            assert row["answered"] == 2, "в «тайном» завершать нечего"
            assert row["kind_label"] == "Тайное совпадение"
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_zakrytyi_krug_otdaet_tolko_itog_chata():
    async def body():
        from services import sales_secret as ss
        pool = await _pool()
        try:
            rid = await _round(pool, _ME, title="Закрытый", kind="match",
                               status="closed")
            await pool.execute(
                "UPDATE secret_rounds SET closed_at=now(), result='{}'::jsonb"
                " WHERE id=$1", rid)
            row = (await ss.mine(pool, _ME))[0]
            assert row["open"] is False
            assert "кроме них двоих" in row["outcome"]
            assert row["closed_at"], "время закрытия должно быть видно"
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())
