"""Поведенческая маскировка: рассылка — малая доля реалистичной активности.

Telegram банит по поведенческому следу: аккаунт, который только рассылает и
ничего больше, вычисляется как спам-бот. Маскировка смотрит в журнал операций:
есть ли у аккаунта органика (прогрев, action='warmup') рядом с рассылкой
(dm/join/pub). Засвеченные уходят в конец ротации.
"""
from __future__ import annotations

import asyncio
import os
from pathlib import Path

import pytest

from services import behavioral_camouflage as C

ROOT = Path(__file__).resolve().parent.parent


def test_pure_outreach_is_exposed():
    v = C.classify(organic_days=0, outreach_days=5)
    assert v["verdict"] == "exposed"
    assert "спам-профиль" in C.reason_ru(v)


def test_balanced_account_is_ok():
    v = C.classify(organic_days=5, outreach_days=5)
    assert v["verdict"] == "ok" and C.reason_ru(v) == ""


def test_thin_cover_is_flagged_but_not_exposed():
    v = C.classify(organic_days=1, outreach_days=6)
    assert v["verdict"] == "low_cover"
    assert "тонкое" in C.reason_ru(v)


def test_too_little_outreach_is_not_judged():
    assert C.classify(organic_days=0, outreach_days=2)["verdict"] == "thin_data"


def test_order_moves_exposed_to_the_end_keeping_order():
    cycle = [{"id": 1}, {"id": 2}, {"id": 3}, {"id": 4}]
    out = C.order_covered_first(cycle, {1, 3})
    assert [a["id"] for a in out] == [2, 4, 1, 3]


def test_no_exposed_keeps_cycle_unchanged():
    cycle = [{"id": 1}, {"id": 2}]
    assert C.order_covered_first(cycle, set()) is cycle


def test_the_accounts_screen_has_the_camouflage_toggle():
    js = (ROOT / "mini_app" / "screens" / "accounts_list.js").read_text(encoding="utf-8")
    assert 'id="fsCamo"' in js and "fsSetCamo" in js and "camouflage:" in js


def test_the_dm_engine_orders_by_camouflage():
    engine = (ROOT / "services" / "dm_engine.py").read_text(encoding="utf-8")
    assert "behavioral_camouflage" in engine and "order_covered_first" in engine


DSN = os.getenv("INFRAGRAM_TEST_DSN")


@pytest.mark.skipif(not DSN, reason="нужен живой PostgreSQL")
def test_exposure_counts_days_not_rows_postgres():
    import asyncpg

    OWNER = 991201

    async def go():
        async with asyncpg.create_pool(DSN, min_size=1, max_size=2) as pool:
            await pool.execute("DELETE FROM operation_audit WHERE owner_id=$1", OWNER)
            a_exposed, a_covered = 8101, 8102
            rows = []
            # Засвеченный: рассылка в 4 разных дня, прогрева нет вовсе.
            # Много строк рассылки в день — счёт по ДНЯМ, а не по строкам.
            for d in range(4):
                for _ in range(30):
                    rows.append((OWNER, a_exposed, "dm", "sent",
                                 f"now() - interval '{d} days'"))
            # Прикрытый: рассылка 4 дня И прогрев 3 дня.
            for d in range(4):
                rows.append((OWNER, a_covered, "dm", "sent", f"now() - interval '{d} days'"))
            for d in range(3):
                rows.append((OWNER, a_covered, "warmup", "ok", f"now() - interval '{d} days'"))
            for (o, acc, act, res, when) in rows:
                await pool.execute(
                    f"INSERT INTO operation_audit(owner_id, account_id, action, result, occurred_at) "
                    f"VALUES($1,$2,$3,$4,{when})", o, acc, act, res)
            exp = await C.account_exposure(pool, OWNER, [a_exposed, a_covered])
            rested = await C.exposed_accounts(pool, OWNER, [a_exposed, a_covered])
            await pool.execute("DELETE FROM operation_audit WHERE owner_id=$1", OWNER)
            return exp, rested, (a_exposed, a_covered)

    exp, rested, (a_exposed, a_covered) = asyncio.run(go())
    assert exp[a_exposed]["verdict"] == "exposed"
    assert exp[a_exposed]["outreach_days"] == 4 and exp[a_exposed]["organic_days"] == 0
    assert exp[a_covered]["verdict"] == "ok"
    assert exp[a_covered]["organic_days"] == 3
    assert rested == {a_exposed}
