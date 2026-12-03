"""Тёплые пути: первый контакт — с аккаунта, у которого есть общий чат с целью.

Холодное ЛС от незнакомца банится и собирает жалобы в разы чаще, чем сообщение
от co-member. Надёжный общий чат без обращений к Telegram: аккаунт, собравший
аудиторию парсером, состоял в группе-источнике, значит co-member её целей. Такой
аккаунт движок ставит первым в ротацию.
"""
from __future__ import annotations

import asyncio
import os
from pathlib import Path

import pytest

from services import warm_paths as W

ROOT = Path(__file__).resolve().parent.parent


def test_order_puts_warm_accounts_first_keeping_order():
    cycle = [{"id": 1}, {"id": 2}, {"id": 3}, {"id": 4}]
    out = W.order_warm_first(cycle, {3, 4})
    assert [a["id"] for a in out] == [3, 4, 1, 2]


def test_no_warm_set_keeps_cycle_unchanged():
    cycle = [{"id": 1}, {"id": 2}]
    assert W.order_warm_first(cycle, set()) is cycle


def test_the_accounts_screen_has_the_warm_toggle():
    js = (ROOT / "mini_app" / "screens" / "accounts_list.js").read_text(encoding="utf-8")
    assert 'id="fsWarm"' in js and "fsSetWarm" in js and "warm_paths:" in js


def test_the_dm_engine_orders_warm_first():
    engine = (ROOT / "services" / "dm_engine.py").read_text(encoding="utf-8")
    assert "warm_paths" in engine and "order_warm_first" in engine


DSN = os.getenv("INFRAGRAM_TEST_DSN")


@pytest.mark.skipif(not DSN, reason="нужен живой PostgreSQL")
def test_warm_accounts_from_the_parsing_account_postgres():
    import asyncpg

    OWNER = 991101

    async def go():
        async with asyncpg.create_pool(DSN, min_size=1, max_size=2) as pool:
            await pool.execute("DELETE FROM parser_runs WHERE owner_id=$1", OWNER)
            parser_acc, other_acc = 8001, 8002
            run_a = await pool.fetchval(
                "INSERT INTO parser_runs(owner_id, source_type, source_ref, "
                "parse_type, account_id) VALUES($1,'group','@src','members',$2) "
                "RETURNING id", OWNER, parser_acc)
            run_other = await pool.fetchval(
                "INSERT INTO parser_runs(owner_id, source_type, source_ref, "
                "parse_type, account_id) VALUES($1,'group','@other','members',$2) "
                "RETURNING id", OWNER, 9999)
            # Аудитория из прогона run_a: тёплый — аккаунт, который её собрал.
            warm = await W.warm_accounts(
                pool, OWNER, [parser_acc, other_acc], "parsed_audience", run_a)
            # Аудитория «все прогоны» (target_id=0): источники смешаны — пусто.
            mixed = await W.warm_accounts(
                pool, OWNER, [parser_acc, other_acc], "parsed_audience", 0)
            # Чужой прогон: наш аккаунт не собирал его — не тёплый.
            not_ours = await W.warm_accounts(
                pool, OWNER, [parser_acc, other_acc], "parsed_audience", run_other)
            # Не парсенная аудитория (сегмент) — тёплых путей нет.
            seg = await W.warm_accounts(
                pool, OWNER, [parser_acc, other_acc], "segment", run_a)
            await pool.execute("DELETE FROM parser_runs WHERE owner_id=$1", OWNER)
            return warm, mixed, not_ours, seg, parser_acc

    warm, mixed, not_ours, seg, parser_acc = asyncio.run(go())
    assert warm == {parser_acc}
    assert mixed == set()
    assert not_ours == set()
    assert seg == set()
