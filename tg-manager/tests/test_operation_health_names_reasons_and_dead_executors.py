"""Отчёт «Сбои операций»: причины по целям и операции умершего исполнителя.

Находки Q в сквозном сценарии S1+S2 (COORDINATION.md, 22.12 15:40 UTC):

* в «самых частых ошибках» у частичной операции стояла её сводка
  («✅ Добавлено 1/2…»), у рассылки — «доставлено 1 из 3». Причины по целям
  (приватность, флуд) есть в журнале кодами, а отчёт их не называл. Теперь
  отчёт отдаёт `reasons`: самые частые коды итога строк журнала, кроме успеха
  и пропусков, с русской подписью;
* операция, у которой умер исполнитель, числилась «Выполняется», а зависшей
  отчёт называл её только по порогу `stuck_after_s` (часы), хотя сторож вернёт
  её в очередь уже через 60 минут. Теперь запущенная операция, чей процесс
  (claimed_by) молчит дольше окна хартбита, считается зависшей сразу.
"""
from __future__ import annotations

import asyncio
import os
from datetime import UTC, datetime, timedelta

import pytest

from services import operation_health as H

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
OWNER, STRANGER = 993881, 993882
NOW = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)


def test_a_running_operation_of_a_dead_executor_is_stuck_at_once():
    rows = [
        {"op_type": "mass_invite", "status": "running", "started_at": NOW - timedelta(minutes=2),
         "created_at": NOW - timedelta(minutes=3), "scheduled_for": None, "executor_gone": True},
        {"op_type": "mass_invite", "status": "running", "started_at": NOW - timedelta(minutes=2),
         "created_at": NOW - timedelta(minutes=3), "scheduled_for": None, "executor_gone": False},
    ]
    assert H.stuck_ids(rows, lambda _t: 6 * 3600, now=NOW) == {"mass_invite": 1}


def test_reasons_carry_the_code_and_its_label():
    out = H.reasons([{"op_type": "mass_invite", "code": "privacy_restricted", "n": 2},
                     {"op_type": "run_broadcast", "code": "flood_wait", "n": 1},
                     {"op_type": "x", "code": None, "n": 5}],
                    lambda t: "тип " + t)
    assert out == [
        {"op_type": "mass_invite", "label": "тип mass_invite", "code": "privacy_restricted",
         "reason": "Закрыл приглашения в настройках", "count": 2},
        {"op_type": "run_broadcast", "label": "тип run_broadcast", "code": "flood_wait",
         "reason": "Пауза Telegram (FloodWait)", "count": 1},
    ]


def test_success_and_skips_are_not_reasons():
    for code in ("ok", "already_member", "skipped_dedup", "skipped_opt_out"):
        assert f"'{code}'" in H.REASONS_SQL.split("NOT IN", 1)[1]


def test_the_route_asks_for_both():
    with open(os.path.join(os.path.dirname(H.__file__), "mini_app_operations.py"),
              encoding="utf-8") as f:
        src = f.read()
    assert "health.REASONS_SQL" in src and 'report["reasons"]' in src
    assert "health.IN_FLIGHT_SQL, uid, float(_EXECUTOR_DEAD_S)" in src


@pytest.mark.skipif(not DSN, reason="нужен INFRAGRAM_TEST_DSN (живой Postgres)")
def test_the_route_names_reasons_and_dead_executors_for_the_owner_only():
    import asyncpg
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer

    from services import mini_app_api as M

    async def go():
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=4)

        async def clean():
            await pool.execute("DELETE FROM operation_log WHERE op_id IN (SELECT id FROM "
                               "operation_queue WHERE owner_id = ANY($1::bigint[]))",
                               [OWNER, STRANGER])
            await pool.execute("DELETE FROM operation_queue WHERE owner_id = ANY($1::bigint[])",
                               [OWNER, STRANGER])
            await pool.execute("DELETE FROM process_heartbeats WHERE worker_id LIKE 'health-test-%'")

        try:
            await clean()
            await pool.execute(
                "INSERT INTO process_heartbeats(worker_id, role, started_at, last_seen) "
                "VALUES('health-test-alive', 'worker', now(), now())")
            ins = ("INSERT INTO operation_queue(owner_id, op_type, status, started_at, claimed_by) "
                   "VALUES($1, $2, $3, now() - interval '2 minutes', $4) RETURNING id")
            await pool.fetchval(ins, OWNER, "mass_invite", "running", "health-test-gone")
            await pool.fetchval(ins, OWNER, "mass_invite", "running", "health-test-alive")
            partial = await pool.fetchval(ins, OWNER, "mass_invite", "partial", None)
            foreign = await pool.fetchval(ins, STRANGER, "mass_invite", "partial", None)
            log = ("INSERT INTO operation_log(op_id, step_num, target, status, message, outcome) "
                   "VALUES($1, $2, $3, $4, $5, $6)")
            await pool.execute(log, partial, 1, "@a", "ok", None, "ok")
            await pool.execute(log, partial, 2, "@b", "error", "privacy", "privacy_restricted")
            await pool.execute(log, partial, 3, "@c", "error", "privacy", "privacy_restricted")
            await pool.execute(log, partial, 4, "@d", "skipped", None, "skipped_dedup")
            await pool.execute(log, foreign, 1, "@z", "error", "flood", "flood_wait")

            orig = M._get_uid
            M._get_uid = lambda r: OWNER
            try:
                app = web.Application()
                M.setup_routes(app, pool)
                async with TestClient(TestServer(app)) as client:
                    resp = await client.get("/api/miniapp/operations/health?days=1")
                    body = await resp.json()
            finally:
                M._get_uid = orig
            return resp.status, body
        finally:
            await clean()
            await pool.close()

    status, body = asyncio.run(go())
    assert status == 200, body
    assert body["totals"]["stuck"] == 1, "операция умершего исполнителя не признана зависшей"
    assert [(r["code"], r["count"]) for r in body["reasons"]] == [("privacy_restricted", 2)], (
        "в причинах должны быть только свои неуспешные цели")
    assert body["reasons"][0]["reason"] == "Закрыл приглашения в настройках"
