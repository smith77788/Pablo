"""Разбор жалоб на НАСТОЯЩЕМ Postgres: группа только из разных клиентов.

Что порог «не меньше двух РАЗНЫХ клиентов» держится на живых строках, что
товар подтягивается из заказа клиента и что чужие жалобы не попадают в чужой
разбор, иначе не проверить. ДАННЫЕ СИНТЕТИЧЕСКИЕ.
"""
from __future__ import annotations

import asyncio
import json
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(
    not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")

_ME = 990_997_701
_OTHER = 990_997_702
_CHAT = [700_100]


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


async def _pool():
    import asyncpg
    pool = await asyncpg.create_pool(DSN, min_size=1, max_size=3)
    await _clean(pool)
    return pool


async def _clean(pool):
    owners = [_ME, _OTHER]
    await pool.execute(
        "DELETE FROM crm_aftercare_marks WHERE owner_id = ANY($1::bigint[])", owners)
    await pool.execute(
        "DELETE FROM bot_sales_orders WHERE owner_id = ANY($1::bigint[])", owners)
    await pool.execute(
        "DELETE FROM unified_contacts WHERE owner_id = ANY($1::bigint[])", owners)


async def _contact(pool, owner):
    _CHAT[0] += 1
    return await pool.fetchval(
        "INSERT INTO unified_contacts(owner_id, telegram_user_id, first_name)"
        " VALUES($1,$2,'Синтетик') RETURNING id", int(owner), _CHAT[0]), _CHAT[0]


async def _order(pool, owner, chat_id, product):
    await pool.execute(
        "INSERT INTO bot_sales_orders(owner_id, bot_id, customer_chat_id, items,"
        " status, created_at)"
        " VALUES($1,$2,$3,$4::jsonb,'new', now() - INTERVAL '2 days')",
        int(owner), -int(owner), int(chat_id),
        json.dumps([{"name": product, "qty": 1}], ensure_ascii=False))


async def _unhappy(pool, owner, contact_id, quote, ref="r1"):
    await pool.execute(
        "INSERT INTO crm_aftercare_marks(owner_id, contact_id, kind, ref, quote)"
        " VALUES($1,$2,'unhappy',$3,$4)", int(owner), contact_id, ref, quote)


def test_odin_klient_dvazhdy_gruppu_ne_delaet():
    async def body():
        from services import crm_complaints as cc
        pool = await _pool()
        try:
            cid, chat = await _contact(pool, _ME)
            await _order(pool, _ME, chat, "Свеча тыква")
            await _unhappy(pool, _ME, cid, "свеча плохого качества", ref="a")
            await _unhappy(pool, _ME, cid, "опять качество подвело", ref="b")
            assert await cc.report(pool, _ME) == [], (
                "две жалобы одного клиента — это один случай, а не партия")
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_dva_raznyh_klienta_na_odin_tovar_dayut_gruppu():
    async def body():
        from services import crm_complaints as cc
        pool = await _pool()
        try:
            for quote in ("качество ужасное", "качество не то"):
                cid, chat = await _contact(pool, _ME)
                await _order(pool, _ME, chat, "Свеча тыква")
                await _unhappy(pool, _ME, cid, quote)
            groups = await cc.report(pool, _ME)
            names = [g["name"] for g in groups]
            assert "Свеча тыква" in names, names
            g = next(g for g in groups if g["name"] == "Свеча тыква")
            assert g["clients"] == 2 and g["kind"] == "product"
            task = cc.task_of(g)
            assert task["who"] == "поставщику" and "Свеча тыква" in task["text"]
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_chuzhie_zhaloby_v_chuzhoi_razbor_ne_popadayut():
    async def body():
        from services import crm_complaints as cc
        pool = await _pool()
        try:
            for quote in ("качество ужасное", "качество не то"):
                cid, chat = await _contact(pool, _OTHER)
                await _order(pool, _OTHER, chat, "Чужая свеча")
                await _unhappy(pool, _OTHER, cid, quote)
            assert await cc.report(pool, _ME) == []
            assert await cc.report(pool, _OTHER), "у своего владельца группа есть"
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())
