"""Manual launch schedule guard and pause/resume checks.

The shared run-now transition may clear a fresh owned schedule, but not a
known worker wait, approval, or pause. A repeated request is not a new receipt.
PostgreSQL and signed loopback HTTP check the actual owner transition.
"""
from __future__ import annotations

import asyncio
import glob
import inspect
import os
import re

import pytest

from tests.miniapp_source import api_function, js_function, miniapp_source
from tests.miniapp_source import api_source
from services import op_owner_controls

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark_pg = pytest.mark.skipif(
    not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OWNER = 991701
OTHER_OWNER = 991702

_LOOP: "asyncio.AbstractEventLoop | None" = None


def _run(coro):
    global _LOOP
    if _LOOP is None or _LOOP.is_closed():
        _LOOP = asyncio.new_event_loop()
        asyncio.set_event_loop(_LOOP)
    return _LOOP.run_until_complete(coro)


def _read(rel: str) -> str:
    with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
        return f.read()


# ── статика: маршрут, обработчик, фронтенд ───────────────────────────────────

def test_run_now_route_registered():
    src = api_source()
    assert 'app.router.add_post("/api/miniapp/operation/{op_id}/run_now", run_now_operation)' in src


def test_run_now_handler_scoped_and_pending_only():
    assert "request_run_now(pool, op_id, uid)" in api_function("run_now_operation")
    seg = inspect.getsource(op_owner_controls.request_run_now)
    assert "SET scheduled_for=NULL" in seg
    assert "status='pending'" in seg
    assert "owner_id=$2" in seg


def test_resume_operation_does_not_touch_scheduled_for():
    """«Возобновить» возвращает операцию в прежнее состояние, не торопя её.

    Раньше возобновление заодно снимало scheduled_for — как быстрый способ
    поторопить отложенную операцию. Для этого появилась отдельная кнопка
    «Запустить сейчас», а побочный эффект ломал два сценария: пост, заведённый
    на «завтра в 9:00», после паузы уходил в реальные каналы немедленно, и
    флуд-пауза, живущая в том же поле, снималась в обход Telegram.

    Тест раньше требовал обратного и этого не показывал: файл целиком
    пропускается без INFRAGRAM_TEST_DSN, поэтому противоречие с кодом никто не
    видел. Теперь он стережёт принятое решение.
    """
    seg = api_function("resume_operation")
    body = seg[seg.index("uid = _get_uid(request)"):]
    assert "scheduled_for" not in body, (
        "возобновление снова трогает время запуска — запланированное владельцем "
        "время и флуд-пауза будут сниматься в обход")

    # Поторопить операцию можно, но это отдельное явное действие.
    run_now = inspect.getsource(op_owner_controls.request_run_now)
    assert "scheduled_for=NULL" in run_now, (
        "«Запустить сейчас» обязано снимать расписание — иначе торопить нечем")


def test_ui_has_run_now_button_only_for_scheduled_pending():
    ui = miniapp_source()
    assert "runNowOp" in ui
    seg = js_function("runNowOp")
    assert "/run_now" in seg

    # Кнопка условна на реально будущем scheduled_for — не на любом pending.
    # Блок управления — _opDetControlsHtml, ветка ожидающей операции.
    j = ui.index("if (lc === 'waiting')", ui.index("function _opDetControlsHtml("))
    block = ui[j:j + 700]
    assert "opDetAct('run_now'" in block
    assert "if (sched)" in block
    assert "runNowOp(id, run)" in js_function("opDetAct")
    assert "${OPDET_RUN}" in block


# ── реальный Postgres: DB-эффект и подбор кандидатов op_worker ──────────────

@pytest.fixture(scope="module")
def pool():
    import asyncpg

    async def _mk():
        p = await asyncpg.create_pool(DSN, min_size=1, max_size=4)
        files = ["schema.sql"] + sorted(
            glob.glob(os.path.join(ROOT, "schema_v*.sql")),
            key=lambda p_: int(re.search(r"schema_v(\d+)", p_).group(1)))
        for f in files:
            path = f if os.path.isabs(f) else os.path.join(ROOT, f)
            if not os.path.exists(path):
                continue
            try:
                await p.execute(open(path, encoding="utf-8").read())
            except Exception:
                pass
        return p

    try:
        p = _run(_mk())
    except Exception as exc:
        pytest.skip(f"Postgres по INFRAGRAM_TEST_DSN недоступен: {str(exc)[:120]}")
    yield p
    _run(p.execute("DELETE FROM operation_queue WHERE owner_id IN ($1,$2)", OWNER, OTHER_OWNER))
    _run(p.close())


@pytest.fixture(autouse=True)
def _clean(request):
    # Чистка нужна только проверкам, которые работают с базой. Пока эта
    # фикстура просила `pool` сама, базу просил КАЖДЫЙ тест модуля: без
    # INFRAGRAM_TEST_DSN фикстура пула зовёт pytest.skip, и вместе с
    # DB-проверками молча пропадали проверки по исходникам — регистрация
    # маршрута, скоуп по владельцу, кнопка в мини-аппе. Локально они не шли
    # НИ РАЗУ, а в CI любая заминка базы превращала их в «пропущено» на
    # зелёном прогоне. Пул запрашивается лениво: только если его просит сам
    # тест.
    if "pool" not in request.fixturenames:
        yield
        return
    pool = request.getfixturevalue("pool")
    _run(pool.execute("DELETE FROM operation_queue WHERE owner_id IN ($1,$2)", OWNER, OTHER_OWNER))
    yield


async def _mk_scheduled_op(pool, owner_id: int, seconds_ahead: int = 300) -> int:
    return await pool.fetchval(
        "INSERT INTO operation_queue(owner_id, op_type, status, params, total_items, "
        "label, scheduled_for) "
        "VALUES($1,'check_accounts_health','pending','{}',1,'run-now test', "
        "now() + make_interval(secs => $2)) RETURNING id",
        owner_id, seconds_ahead,
    )


def test_run_now_makes_op_worker_pick_the_operation_up_immediately(pool):
    op_id = _run(_mk_scheduled_op(pool, OWNER))

    is_candidate_before = _run(pool.fetchval(
        "SELECT COUNT(*) FROM operation_queue "
        "WHERE id=$1 AND status='pending' AND (scheduled_for IS NULL OR scheduled_for <= now())",
        op_id))
    assert is_candidate_before == 0, "тест бессмысленнен, если операция и так уже готова"

    # Тот же UPDATE, что делает run_now_operation.
    row = _run(op_owner_controls.request_run_now(pool, op_id, OWNER))
    assert row is not None

    is_candidate_after = _run(pool.fetchval(
        "SELECT COUNT(*) FROM operation_queue "
        "WHERE id=$1 AND status='pending' AND (scheduled_for IS NULL OR scheduled_for <= now())",
        op_id))
    assert is_candidate_after == 1, "после run_now операция обязана стать кандидатом для воркера"


def test_run_now_is_owner_scoped(pool):
    op_id = _run(_mk_scheduled_op(pool, OWNER))

    row = _run(op_owner_controls.request_run_now(pool, op_id, OTHER_OWNER))
    assert row is None, "чужой владелец не должен мочь поторопить чужую операцию"

    still_scheduled = _run(pool.fetchval(
        "SELECT scheduled_for IS NOT NULL FROM operation_queue WHERE id=$1", op_id))
    assert still_scheduled is True


def test_run_now_does_not_touch_running_or_paused(pool):
    op_id = _run(_mk_scheduled_op(pool, OWNER))
    _run(pool.execute("UPDATE operation_queue SET status='running' WHERE id=$1", op_id))

    row = _run(op_owner_controls.request_run_now(pool, op_id, OWNER))
    assert row is None, "запущенную операцию 'запустить сейчас' не должно трогать"


def test_resume_preserves_scheduled_time_on_real_database(pool):
    op_id = _run(_mk_scheduled_op(pool, OWNER, seconds_ahead=600))
    _run(pool.execute("UPDATE operation_queue SET status='paused' WHERE id=$1", op_id))
    previous = _run(pool.fetchval("SELECT scheduled_for FROM operation_queue WHERE id=$1", op_id))
    assert _run(op_owner_controls.resume_one_transition(pool, op_id, OWNER)) == "pending"
    assert _run(pool.fetchval("SELECT scheduled_for FROM operation_queue WHERE id=$1", op_id)) == previous


@pytest.mark.parametrize("set_clause", [
    "requires_approval=TRUE",
    "pause_requested=TRUE",
    "acct_wait_since=now()",
    "claimed_by='synthetic-retired-worker'",
    "last_error='synthetic protected wait'",
    "retry_count=1",
    "scheduled_for=now() - interval '1 minute'",
])
def test_run_now_preserves_ineligible_schedule(pool, set_clause):
    op_id = _run(_mk_scheduled_op(pool, OWNER))
    _run(pool.execute(f"UPDATE operation_queue SET {set_clause} WHERE id=$1", op_id))
    previous = _run(pool.fetchval("SELECT scheduled_for FROM operation_queue WHERE id=$1", op_id))
    ok, _ = _run(op_owner_controls.run_now(pool, op_id, OWNER))
    assert not ok
    assert _run(pool.fetchval("SELECT scheduled_for FROM operation_queue WHERE id=$1", op_id)) == previous


def test_run_now_reports_only_one_change_to_an_owned_schedule(pool):
    op_id = _run(_mk_scheduled_op(pool, OWNER))
    assert _run(op_owner_controls.run_now(pool, op_id, OTHER_OWNER))[0] is False
    assert _run(op_owner_controls.run_now(pool, op_id, OWNER))[0] is True
    assert _run(pool.fetchval("SELECT scheduled_for FROM operation_queue WHERE id=$1", op_id)) is None
    assert _run(op_owner_controls.run_now(pool, op_id, OWNER))[0] is False


def test_miniapp_run_now_returns_one_owned_schedule_receipt(pool, monkeypatch):
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer
    from services import mini_app_api, mini_app_operations
    from services.mini_app_auth import make_token

    async def go():
        key = "synthetic-run-now-http"
        monkeypatch.setattr(mini_app_api, "_bot_token", lambda: key)
        op_id = await _mk_scheduled_op(pool, OWNER)
        when = await pool.fetchval("SELECT scheduled_for FROM operation_queue WHERE id=$1", op_id)
        app = web.Application()
        mini_app_operations.setup_routes(app, pool)
        async with TestClient(TestServer(app)) as client:
            async def post(actor):
                async with client.post(
                    f"/api/miniapp/operation/{op_id}/run_now",
                    headers={"Authorization": "Bearer " + make_token(actor, key)},
                ) as response:
                    return response.status

            assert await post(OTHER_OWNER) == 404
            await pool.execute(
                "UPDATE operation_queue SET acct_wait_since=now() WHERE id=$1", op_id)
            assert await post(OWNER) == 409
            assert await pool.fetchval(
                "SELECT scheduled_for FROM operation_queue WHERE id=$1", op_id) == when
            await pool.execute(
                "UPDATE operation_queue SET acct_wait_since=NULL WHERE id=$1", op_id)
            assert sorted(await asyncio.gather(post(OWNER), post(OWNER))) == [200, 409]
            row = await pool.fetchrow(
                "SELECT status, scheduled_for FROM operation_queue WHERE id=$1", op_id)
            assert tuple(row) == ("pending", None)

    _run(go())


@pytest.mark.parametrize("scenario", ["fresh", "prior_reason", "owner_time", "paused", "approval"])
def test_dispatch_recovery_keeps_new_delay_distinct_from_owner_schedule(pool, scenario):
    from services import op_status, op_worker

    async def go():
        op_id = await _mk_scheduled_op(pool, OWNER, 7200)
        before = await pool.fetchval("SELECT scheduled_for FROM operation_queue WHERE id=$1", op_id)
        claimed = await pool.fetchval("""
            UPDATE operation_queue SET status='running', claimed_by=$2, started_at=now(),
                scheduled_for=CASE WHEN $3 IN ('fresh','prior_reason') THEN NULL ELSE scheduled_for END,
                last_error=CASE WHEN $3='prior_reason' THEN 'synthetic existing reason' ELSE NULL END,
                pause_requested=$3='paused', requires_approval=$3='approval'
            WHERE id=$1 RETURNING started_at
        """, op_id, op_worker._WORKER_ID, scenario)
        await op_worker._recover_claimed_dispatch(
            pool, op_id, OWNER, claimed, where="synthetic_dispatch_admit_retry")
        row = await pool.fetchrow("""
            SELECT status, scheduled_for, last_error, started_at, claimed_by
            FROM operation_queue WHERE id=$1
        """, op_id)
        assert row["started_at"] is None and row["claimed_by"] is None
        if scenario in {"fresh", "prior_reason"}:
            assert row["status"] == "pending" and row["scheduled_for"] is not None
            if scenario == "prior_reason":
                assert row["last_error"] == "synthetic existing reason"
            assert (await op_owner_controls.run_now(pool, op_id, OWNER))[0] is False
            assert await pool.fetchval(
                "SELECT scheduled_for FROM operation_queue WHERE id=$1", op_id) == row["scheduled_for"]
            if scenario == "fresh":
                reason_sql = ("SELECT " + op_status.sql_error_reason() +
                              " FROM operation_queue WHERE id=$1")
                assert await pool.fetchval(reason_sql, op_id) == op_status.DISPATCH_ADMIT_RECHECK
                await pool.execute("UPDATE operation_queue SET status='done' WHERE id=$1", op_id)
                assert await pool.fetchval(reason_sql, op_id) is None
                await pool.execute(
                    "UPDATE operation_queue SET status='failed',error_msg='synthetic actual error' WHERE id=$1", op_id)
                assert await pool.fetchval(reason_sql, op_id) == "synthetic actual error"
        else:
            assert row["status"] == {"owner_time": "pending", "paused": "paused",
                                     "approval": "waiting_approval"}[scenario]
            assert row["scheduled_for"] == before and row["last_error"] is None

    _run(go())
