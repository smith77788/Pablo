"""Журнал Контролёра на НАСТОЯЩЕМ Postgres: читается то, что записано.

`recent` — это JOIN журнала с кандидатами Куратора и отбор по окну и
владельцу. Что судьба исправления берётся из живой строки кандидата, что
выводы «ok» не показываются и что чужой журнал не виден, проверяется только
на живых строках.
"""
from __future__ import annotations

import asyncio
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(
    not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")

_ME = 990_997_201
_OTHER = 990_997_202
_BOT = 7_997_201


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


async def _pool():
    import asyncpg
    pool = await asyncpg.create_pool(DSN, min_size=1, max_size=3)
    await _clean(pool)
    return pool


async def _clean(pool):
    for owner in (_ME, _OTHER):
        await pool.execute(
            "DELETE FROM bot_sales_qc_findings WHERE owner_id=$1", owner)
        await pool.execute(
            "DELETE FROM bot_sales_kb_candidates WHERE owner_id=$1", owner)
        await pool.execute(
            "DELETE FROM bot_sales_personas WHERE owner_id=$1", owner)
    await pool.execute("DELETE FROM managed_bots WHERE added_by=$1", _ME)


async def _persona(pool, owner):
    await pool.execute(
        "INSERT INTO managed_bots(bot_id, added_by, token, username, first_name,"
        " is_active) VALUES($1,$2,'synthetic-not-a-token','synthetic_qc',"
        "'Синтетический бот',TRUE) ON CONFLICT (bot_id) DO NOTHING", _BOT, _ME)
    return await pool.fetchval(
        "INSERT INTO bot_sales_personas(owner_id, bot_id, name) "
        "VALUES($1,$2,'Синтетический продавец') RETURNING id", owner, _BOT)


_SEQ = [0]


async def _finding(pool, owner, pid, *, kind, cand=None, ago_days=1):
    _SEQ[0] += 1
    await pool.execute(
        "INSERT INTO bot_sales_qc_findings(owner_id, persona_id, dialog_id,"
        " bot_id, customer_chat_id, kind, reason, candidate_id, created_at)"
        " VALUES($1,$2,$3,$4,$5,$6,'синтетическая причина',$7,"
        "        now() - make_interval(days => $8))",
        owner, pid, 700_000 + _SEQ[0], _BOT, 603_000 + _SEQ[0], kind, cand,
        int(ago_days))


async def _candidate(pool, owner, pid, status):
    return await pool.fetchval(
        "INSERT INTO bot_sales_kb_candidates(owner_id, persona_id, kind,"
        " question, answer, source, dedup_key, status)"
        " VALUES($1,$2,'faq','Синтетический вопрос?','Синтетический ответ',"
        "        'quality',$3,$4) RETURNING id",
        owner, pid, f"synthetic-{status}-{pid}", status)


def test_судьба_исправления_берётся_из_живой_строки():
    from services import sales_qc as qc

    async def body():
        pool = await _pool()
        try:
            pid = await _persona(pool, _ME)
            cand = await _candidate(pool, _ME, pid, "proposed")
            await _finding(pool, _ME, pid, kind="lost", cand=cand)
            row = (await qc.recent(pool, _ME))[0]
            assert row["kind"] == "lost"
            assert qc.fix_label(row["fix"]) == "исправление ждёт вашего одобрения"
            await pool.execute(
                "UPDATE bot_sales_kb_candidates SET status='approved' WHERE id=$1",
                cand)
            row2 = (await qc.recent(pool, _ME))[0]
            assert qc.fix_label(row2["fix"]) == "исправление в базе знаний"
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_выводы_ok_и_старое_не_показываются():
    from services import sales_qc as qc

    async def body():
        pool = await _pool()
        try:
            pid = await _persona(pool, _ME)
            await _finding(pool, _ME, pid, kind="ok")
            await _finding(pool, _ME, pid, kind="wrong", ago_days=30)
            assert await qc.recent(pool, _ME, days=14) == []
            await _finding(pool, _ME, pid, kind="wrong", ago_days=1)
            assert [r["kind"] for r in await qc.recent(pool, _ME, days=14)] == ["wrong"]
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_чужой_журнал_не_виден():
    from services import sales_qc as qc

    async def body():
        pool = await _pool()
        try:
            pid = await _persona(pool, _OTHER)
            await _finding(pool, _OTHER, pid, kind="unhappy")
            assert await qc.recent(pool, _ME) == []
            assert len(await qc.recent(pool, _OTHER)) == 1
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_вывод_без_исправления_не_обещает_его():
    from services import sales_qc as qc

    async def body():
        pool = await _pool()
        try:
            pid = await _persona(pool, _ME)
            await _finding(pool, _ME, pid, kind="unhappy", cand=None)
            row = (await qc.recent(pool, _ME))[0]
            assert row["fix"] == ""
            assert qc.fix_label(row["fix"]) == ""
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())
