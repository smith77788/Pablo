"""Отчёт «Сбои операций» считает упавшие, зависшие и цели без итога.

Жалоба владельца 21.12.2026: операции падают и зависают, а данных о них почти
нет. Сводка GET /api/miniapp/operations/health отвечает на вопрос «что у меня
ломается» одним экраном. Здесь проверяется:

* разбор зависших: идущая дольше порога исполнителя — зависла, отложенная на
  будущее — нет, ждущая запуска дольше 15 минут — зависла;
* сводка по типам и порядок «худшие сверху»;
* на живом Postgres — что ручка видит только свои операции и правильно
  считает каждую графу.
"""
from __future__ import annotations

import asyncio
import os
from datetime import UTC, datetime, timedelta

import pytest
from services import operation_health as H

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
OWNER = 993871
STRANGER = 993872
NOW = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)


def _row(op_type, status, started=None, created=None, scheduled=None):
    return {"op_type": op_type, "status": status, "started_at": started,
            "created_at": created or NOW - timedelta(hours=1), "scheduled_for": scheduled}


def test_stuck_follows_the_executor_threshold_and_skips_deferred_runs():
    rows = [
        _row("mass_invite", "running", started=NOW - timedelta(hours=3)),   # порог 2 ч — зависла
        _row("mass_invite", "running", started=NOW - timedelta(minutes=30)),  # идёт нормально
        _row("broadcast_x", "pending", created=NOW - timedelta(minutes=20)),  # очередь стоит
        _row("broadcast_x", "pending", scheduled=NOW + timedelta(hours=1)),   # отложена — не беда
        _row("broadcast_x", "pending", created=NOW - timedelta(minutes=5)),   # только что
    ]
    stuck = H.stuck_ids(rows, lambda _t: 2 * 3600, now=NOW)
    assert stuck == {"mass_invite": 1, "broadcast_x": 1}


def test_summary_puts_the_worst_type_first_and_totals_add_up():
    counts = [
        {"op_type": "a", "status": "done", "n": 10},
        {"op_type": "b", "status": "failed", "n": 3},
        {"op_type": "b", "status": "partial", "n": 1},
        {"op_type": "a", "status": "failed", "n": 1},
    ]
    report = H.summarize(counts, {"c": 2}, [{"op_type": "a", "n": 7}],
                         [{"op_type": "b", "error": "нет доступа", "n": 3}],
                         lambda t: "тип " + t)
    assert [r["op_type"] for r in report["types"]] == ["b", "c", "a"]
    assert report["totals"] == {"total": 15, "failed": 4, "partial": 1,
                                "stuck": 2, "no_outcome": 7}
    assert report["errors"] == [{"op_type": "b", "label": "тип b",
                                 "error": "нет доступа", "count": 3}]


@pytest.mark.skipif(not DSN, reason="нужен INFRAGRAM_TEST_DSN (живой Postgres)")
def test_the_route_counts_only_the_owners_operations():
    import asyncpg
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer
    from services import mini_app_api as M

    async def go():
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=4)
        try:
            await pool.execute("DELETE FROM operation_log WHERE op_id IN "
                               "(SELECT id FROM operation_queue WHERE owner_id = ANY($1::bigint[]))",
                               [OWNER, STRANGER])
            await pool.execute("DELETE FROM operation_queue WHERE owner_id = ANY($1::bigint[])",
                               [OWNER, STRANGER])
            ins = ("INSERT INTO operation_queue(owner_id, op_type, status, started_at, last_error) "
                   "VALUES($1, $2, $3, $4, $5) RETURNING id")
            failed = await pool.fetchval(ins, OWNER, "mass_invite", "failed", None, "Аккаунт заблокирован")
            await pool.fetchval(ins, OWNER, "mass_invite", "done", None, None)
            await pool.fetchval(ins, OWNER, "mass_invite", "running",
                                datetime.now(UTC) - timedelta(days=2), None)
            await pool.fetchval(ins, STRANGER, "mass_invite", "failed", None, "чужая")
            # Строка журнала без итога: статус пустой — код не выводится.
            await pool.execute("INSERT INTO operation_log(op_id, step_num, target, status, message) "
                               "VALUES($1, 1, '@x', '', NULL)", failed)
            # И строка с понятным статусом — итог есть.
            await pool.execute("INSERT INTO operation_log(op_id, step_num, target, status, message) "
                               "VALUES($1, 2, '@y', 'ok', NULL)", failed)

            # _get_uid берётся модулем операций при регистрации маршрутов,
            # поэтому подменяем до setup_routes.
            orig = M._get_uid
            M._get_uid = lambda r: OWNER
            try:
                app = web.Application()
                M.setup_routes(app, pool)
                async with TestClient(TestServer(app)) as client:
                    resp = await client.get("/api/miniapp/operations/health?days=1")
                    body = await resp.json()
                    bad = await client.get("/api/miniapp/operations/health?days=3")
            finally:
                M._get_uid = orig
            return resp.status, body, bad.status
        finally:
            await pool.close()

    status, body, bad_status = asyncio.run(go())
    assert status == 200, body
    assert bad_status == 400, "период вне 1 и 7 дней должен быть отказом"
    assert body["totals"]["total"] == 3, "чужая операция попала в отчёт"
    assert body["totals"]["failed"] == 1
    assert body["totals"]["stuck"] == 1, "идущая двое суток операция не признана зависшей"
    assert body["totals"]["no_outcome"] == 1
    assert body["errors"][0]["error"] == "Аккаунт заблокирован"


def test_background_rows_put_the_most_failures_first_and_skip_idle_engines():
    rows = [
        {"engine": "activity", "ok": 9, "failed": 0, "error": None},
        {"engine": "chat_warmup", "ok": 2, "failed": 3, "error": "нет прав писать"},
        {"engine": "content_mesh", "ok": 0, "failed": 0, "error": None},
    ]
    out = H.background(rows)
    assert [b["engine"] for b in out] == ["chat_warmup", "activity"]
    assert out[0]["label"] == "Прогрев в чатах"
    assert out[0]["error"] == "нет прав писать" and out[1]["error"] == ""


@pytest.mark.skipif(not DSN, reason="нужен INFRAGRAM_TEST_DSN (живой Postgres)")
def test_the_route_reports_background_work_of_the_owner_only():
    """Прогрев, активность и сетка контента идут мимо очереди операций.

    Раньше их действия не попадали ни в список операций, ни в отчёт о сбоях:
    владелец не видел, что прогрев неделю падает на одной и той же ошибке.
    """
    import asyncpg
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer
    from services import mini_app_api as M

    async def go():
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=4)

        async def clean():
            await pool.execute("DELETE FROM resource_activity_sessions WHERE owner_id = ANY($1::bigint[])",
                               [OWNER, STRANGER])
            await pool.execute("DELETE FROM chat_warmup_log WHERE owner_id = ANY($1::bigint[])",
                               [OWNER, STRANGER])
            await pool.execute("DELETE FROM content_meshes WHERE owner_id = ANY($1::bigint[])",
                               [OWNER, STRANGER])
            await pool.execute("DELETE FROM tg_accounts WHERE owner_id = ANY($1::bigint[])",
                               [OWNER, STRANGER])

        try:
            await clean()
            for owner in (OWNER, STRANGER):
                acc = await pool.fetchval(
                    "INSERT INTO tg_accounts(owner_id, phone, session_str) "
                    "VALUES($1, $2, 'synthetic') RETURNING id", owner, f"+1000{owner}")
                sess = await pool.fetchval(
                    "INSERT INTO resource_activity_sessions(owner_id) VALUES($1) RETURNING id", owner)
                for ok, err in ((True, None), (True, None), (False, "FloodWait")):
                    await pool.execute(
                        "INSERT INTO resource_activity_log(session_id, account_id, action_type, "
                        "success, error) VALUES($1, $2, 'send_reaction', $3, $4)",
                        sess, acc, ok, err)
                for status, reason in (("ok", ""), ("error", "нет прав писать"),
                                       ("error", "нет прав писать"), ("skipped", "тихий час")):
                    await pool.execute(
                        "INSERT INTO chat_warmup_log(session_id, owner_id, account_id, status, reason) "
                        "VALUES(1, $1, $2, $3, $4)", owner, acc, status, reason)
                mesh = await pool.fetchval(
                    "INSERT INTO content_meshes(owner_id, name) VALUES($1, 'm') RETURNING id", owner)
                target = await pool.fetchval(
                    "INSERT INTO mesh_targets(mesh_id, target_channel) VALUES($1, '@t') RETURNING id",
                    mesh)
                for i, status in enumerate(("sent", "pending")):
                    await pool.execute(
                        "INSERT INTO mesh_queue(mesh_id, target_id, source_msg_id, scheduled_at, "
                        "status) VALUES($1, $2, $3, now(), $4)", mesh, target, i, status)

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
    bg = {b["engine"]: b for b in body["background"]}
    assert set(bg) == {"activity", "chat_warmup", "content_mesh"}, body["background"]
    assert (bg["chat_warmup"]["ok"], bg["chat_warmup"]["failed"]) == (1, 2), \
        "пропуск прогрева посчитан как действие или чужой журнал попал в отчёт"
    assert bg["chat_warmup"]["error"] == "нет прав писать"
    assert (bg["activity"]["ok"], bg["activity"]["failed"]) == (2, 1)
    assert (bg["content_mesh"]["ok"], bg["content_mesh"]["failed"]) == (1, 0), \
        "ждущий пост сетки посчитан как действие"
