"""Подробности отправки на НАСТОЯЩЕМ Postgres: читается последняя запись.

Строка лежит в `strike_reports` с JSONB-подробностями. Что берётся именно
последняя отправка по цели, что чужая запись не видна и что JSON
разбирается в адреса и ошибки, проверяется только на живых строках.
ДАННЫЕ СИНТЕТИЧЕСКИЕ: ни одна настоящая жалоба здесь не отправляется.
"""
from __future__ import annotations

import asyncio
import json
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(
    not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")

_ME = 990_997_301
_OTHER = 990_997_302
_TARGET = "synthetic_target_channel"


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


async def _pool():
    import asyncpg
    pool = await asyncpg.create_pool(DSN, min_size=1, max_size=3)
    await _clean(pool)
    return pool


async def _clean(pool):
    await pool.execute(
        "DELETE FROM strike_reports WHERE owner_id = ANY($1::bigint[])",
        [_ME, _OTHER])


async def _report(pool, owner, *, emails_sent, letters, form_ok, ago_min=1):
    await pool.execute(
        "INSERT INTO strike_reports(owner_id, target, category, tg_reports_sent,"
        " emails_sent, total_reports, details, created_at)"
        " VALUES($1,$2,'synthetic',1,$3,$4,$5::jsonb,"
        "        now() - make_interval(mins => $6))",
        owner, _TARGET, int(emails_sent), int(emails_sent) + 1,
        json.dumps({"emails": letters, "abuse_form": {"ok": form_ok},
                    "tg": {}, "errors": []}, ensure_ascii=False), int(ago_min))


async def _read(pool, owner):
    return await pool.fetchrow(
        "SELECT emails_sent, total_reports, details, created_at"
        "  FROM strike_reports WHERE owner_id=$1 AND target=$2"
        " ORDER BY created_at DESC LIMIT 1", owner, _TARGET)


def test_читается_последняя_отправка_по_цели():
    async def body():
        pool = await _pool()
        try:
            await _report(pool, _ME, emails_sent=0, form_ok=False,
                          letters=[{"to": "abuse@telegram.org", "label": "abuse",
                                    "ok": False, "err": "Email не настроены"}],
                          ago_min=120)
            await _report(pool, _ME, emails_sent=1, form_ok=True,
                          letters=[{"to": "abuse@telegram.org", "label": "abuse",
                                    "ok": True, "err": ""}], ago_min=1)
            row = await _read(pool, _ME)
            assert int(row["emails_sent"]) == 1
            data = row["details"]
            data = data if isinstance(data, dict) else json.loads(data)
            assert data["emails"][0]["ok"] is True
            assert data["abuse_form"]["ok"] is True
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_ошибка_отправителя_сохраняется_словами():
    async def body():
        pool = await _pool()
        try:
            await _report(pool, _ME, emails_sent=0, form_ok=False,
                          letters=[{"to": "abuse@telegram.org", "label": "abuse",
                                    "ok": False, "err": "Email не настроены"}])
            row = await _read(pool, _ME)
            data = row["details"]
            data = data if isinstance(data, dict) else json.loads(data)
            assert data["emails"][0]["err"] == "Email не настроены"
            assert int(row["emails_sent"]) == 0, "неотправленное письмо не считается"
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_чужая_отправка_не_видна():
    async def body():
        pool = await _pool()
        try:
            await _report(pool, _OTHER, emails_sent=2, form_ok=True, letters=[])
            assert await _read(pool, _ME) is None
            assert await _read(pool, _OTHER) is not None
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())
