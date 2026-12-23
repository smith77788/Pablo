"""Плановые прогоны фермы и прогрева не заваливают владельца уведомлениями.

Жалоба владельца 23.12.2026: «полезные важные уведомления теряются среди кучи
ненужных уведомлений Фермы». Отлёжка фермы идёт каждые 15 минут, и у каждого
прогона свой номер операции, а анти-повтор уведомлений шёл по номеру: одна и та
же «отложена: Telegram попросил паузу» или «посты не вышли» приходила каждые 15
минут. Тот же поток заполнял список операций строками «Ферма: отлёжка —
Завершена», а плашка «идёт операция» над всеми экранами показывала отлёжку,
которую владелец не запускал.

Здесь:
* то же уведомление о плановом прогоне второй раз за окно не уходит, даже от
  другой операции; уведомление об операции владельца уходит как раньше;
* итог планового прогона с notify_owner повторяется не чаще окна;
* тихие плановые прогоны фермы не попадают в общий список операций, прогон
  с проблемой и фильтр по типу — попадают;
* плашка «идёт операция» не показывает плановый прогон.
"""
from __future__ import annotations

import asyncio
import json
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
OWNER = 993891
pytestmark = pytest.mark.skipif(not DSN, reason="нужен INFRAGRAM_TEST_DSN (живой Postgres)")


async def _setup(pool):
    await pool.execute("DELETE FROM notification_dedup WHERE user_id=$1", OWNER)
    await pool.execute("DELETE FROM operation_queue WHERE owner_id=$1", OWNER)


async def _op(pool, op_type, status, scheduled, result=None):
    params = {"scheduled": True} if scheduled else {}
    return await pool.fetchval(
        "INSERT INTO operation_queue(owner_id, op_type, status, params, result, started_at) "
        "VALUES($1, $2, $3, $4::jsonb, $5::jsonb, now()) RETURNING id",
        OWNER, op_type, status, json.dumps(params),
        json.dumps(result) if result is not None else None)


def test_the_same_notice_about_scheduled_runs_goes_out_once_per_window(monkeypatch):
    import asyncpg
    from database import db
    from services import op_worker as W

    sent = []

    async def fake_notify(pool, bot, owner_id, pref, text, **kw):
        sent.append(text)
        return True
    monkeypatch.setattr(db, "notify_if_enabled", fake_notify)

    async def go():
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=4)
        try:
            await _setup(pool)
            a = await _op(pool, "farm_tend", "pending", True)
            b = await _op(pool, "farm_tend", "pending", True)
            mine1 = await _op(pool, "mass_invite", "pending", False)
            mine2 = await _op(pool, "mass_invite", "pending", False)
            for op_id in (a, b):
                await W._notify_owner_about_op(
                    pool, object(), OWNER,
                    f"⏸ <b>Операция #{op_id}</b> отложена на 15 мин: Telegram попросил паузу.",
                    dedup_key=f"flood-defer:{op_id}", op_id=op_id)
            for op_id in (mine1, mine2):
                await W._notify_owner_about_op(
                    pool, object(), OWNER,
                    f"⏸ <b>Операция #{op_id}</b> отложена на 15 мин: Telegram попросил паузу.",
                    dedup_key=f"flood-defer:{op_id}", op_id=op_id)
            first = await W._scheduled_report_wanted(
                pool, OWNER, "farm_tend", {"scheduled": True}, {"notify_owner": True},
                "done", "Отлёжка: постов: 3, не опубликовано: 2")
            second = await W._scheduled_report_wanted(
                pool, OWNER, "farm_tend", {"scheduled": True}, {"notify_owner": True},
                "done", "Отлёжка: постов: 4, не опубликовано: 1")
            manual = await W._scheduled_report_wanted(
                pool, OWNER, "farm_tend", {}, {"notify_owner": True}, "done", "x")
            return first, second, manual
        finally:
            await _setup(pool)
            await pool.close()

    first, second, manual = asyncio.run(go())
    assert len(sent) == 3, f"плановая отлёжка повторила одно уведомление: {sent}"
    assert first is True and second is False, "итог отлёжки с проблемой повторился в окне"
    assert manual is True


def test_quiet_scheduled_farm_runs_leave_the_list_and_the_live_bar():
    import asyncpg
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer
    from services import mini_app_api as M
    from services import mini_app_badges

    async def go():
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=4)
        try:
            await _setup(pool)
            quiet = await _op(pool, "farm_tend", "done", True, {"status": "done", "notify_owner": False})
            trouble = await _op(pool, "farm_tend", "done", True, {"status": "done", "notify_owner": True})
            mine = await _op(pool, "mass_invite", "done", False)
            await _op(pool, "farm_tend", "running", True)
            orig = M._get_uid
            M._get_uid = lambda r: OWNER
            try:
                app = web.Application()
                M.setup_routes(app, pool)
                async with TestClient(TestServer(app)) as client:
                    plain = await (await client.get("/api/miniapp/operations")).json()
                    typed = await (await client.get("/api/miniapp/operations?op_type=farm_tend")).json()
            finally:
                M._get_uid = orig
            live, _ = await mini_app_badges.running_op(pool, OWNER)
            return quiet, trouble, mine, plain, typed, live
        finally:
            await _setup(pool)
            await pool.close()

    quiet, trouble, mine, plain, typed, live = asyncio.run(go())
    ids = {o["id"] for o in plain["operations"]}
    assert quiet not in ids, "тихий плановый прогон фермы остался в общем списке"
    assert {trouble, mine} <= ids, "прогон с проблемой или операция владельца пропали"
    assert quiet in {o["id"] for o in typed["operations"]}, "фильтр по типу должен показывать все"
    assert live is None, "плашка показывает плановый прогон, который владелец не запускал"
