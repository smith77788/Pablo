"""Повтор и закрытие по dead letter — по НАСТОЯЩЕМУ Postgres.

Здесь живут запросы, которые нельзя проверить заглушкой пула: она принимает
любые типы параметров и любые имена колонок, поэтому ошибку СВЯЗЫВАНИЯ не видит
в принципе — ровно так пережил релиз сломанный `submit(scheduled_for=…)`,
убивавший все отложенные операции продукта. И ровно так же завышался прогресс
операции служебными строками журнала: на заглушке 21 из 20 выглядело нормально.

Что проверяется на живой базе:

  * `recovery_engine._queue_recovery` — закрытие зависшей операции, исчерпавшей
    повторы: статус параметром, `RETURNING` с `EXTRACT(EPOCH …)`, `result`
    jsonb-ом, снятые часы ожидания флота;
  * `operation_bus.closed_targets_count` — `op_id = ANY($1::bigint[])` плюс
    `count(DISTINCT target)` по всей семье повторов;
  * `operation_bus.resubmit_one` — размер повтора как ОСТАТОК работы, ссылка на
    журнал предка, выброшенное расписание;
  * `operation_bus.resubmit_unfinished` — выборка по `status IN ('failed',
    'partial')` и окну `$2 * INTERVAL '1 hour'`;
  * `recovery_engine._operation_recovery` — эскалация по тому же списку статусов
    вместе с `op_status.sql_error_reason()`.

КАК ЗАПУСТИТЬ — рецепт в докстринге tests/test_op_finish_paths_e2e_postgres.py.
Без INFRAGRAM_TEST_DSN файл пропускается.
"""
from __future__ import annotations

import asyncio
import json
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(
    not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")

OWNER = 990991

_LOOP: "asyncio.AbstractEventLoop | None" = None


def _run(coro):
    global _LOOP
    if _LOOP is None or _LOOP.is_closed():
        _LOOP = asyncio.new_event_loop()
        asyncio.set_event_loop(_LOOP)
    return _LOOP.run_until_complete(coro)


@pytest.fixture(scope="module")
def pool():
    import asyncpg

    async def _boot():
        return await asyncpg.create_pool(DSN, min_size=1, max_size=4)

    try:
        p = _run(_boot())
    except Exception as exc:
        pytest.skip(f"Postgres недоступен: {str(exc)[:120]}")
    try:
        _run(p.fetchval("SELECT 1 FROM operation_queue LIMIT 1"))
    except Exception as exc:
        pytest.skip(f"схема не накатана (запустите соседний e2e-файл): {str(exc)[:80]}")
    yield p
    _run(p.close())


@pytest.fixture(autouse=True)
def clean(pool):
    # Операции продукта закрыты тарифом (OP_REGISTRY[op]["min_plan"]), и шина
    # проверяет его ПЕРЕД постановкой. Без подписки повтор честно отказывал бы
    # PlanRequiredError — на живой базе это видно сразу, на заглушке не видно
    # вообще.
    _run(pool.execute(
        "INSERT INTO subscriptions(user_id, plan, is_active, expires_at) "
        "VALUES($1,'pro',true, now() + interval '30 days') "
        "ON CONFLICT DO NOTHING", OWNER))
    _run(pool.execute(
        "DELETE FROM operation_log WHERE op_id IN "
        "(SELECT id FROM operation_queue WHERE owner_id=$1)", OWNER))
    _run(pool.execute("DELETE FROM operation_queue WHERE owner_id=$1", OWNER))
    yield


async def _op(pool, *, status="running", op_type="mass_invite", params=None,
              total=380, done=203, retry=3, age_min=10) -> int:
    return await pool.fetchval(
        "INSERT INTO operation_queue(owner_id, op_type, status, params, "
        "       total_items, done_items, retry_count, max_retries, label, "
        "       started_at, created_at, acct_wait_since) "
        "VALUES($1,$2,$3,$4::jsonb,$5,$6,$7,3,'Приглашение', "
        "       now() - make_interval(mins => $8), "
        "       now() - make_interval(mins => $8), "
        "       now() - interval '90 minutes') RETURNING id",
        OWNER, op_type, status, json.dumps(params or {}), total, done, retry,
        age_min)


async def _journal(pool, op_id, n_ok, *, prefix="u", status="ok", start=0):
    for i in range(start, start + n_ok):
        await pool.execute(
            "INSERT INTO operation_log(op_id, step_num, target, status) "
            "VALUES($1,$2,$3,$4)", op_id, i, f"{prefix}{i}", status)


def test_dead_letter_closes_with_an_honest_status(pool):
    from services import recovery_engine

    op_id = _run(_op(pool, age_min=600))
    _run(_journal(pool, op_id, 203))

    actions = _run(recovery_engine._queue_recovery(pool, None, OWNER))
    assert len(actions) == 1 and actions[0].action == "fail", "строка не закрыта"
    status, msg = (actions[0].outcome[k] for k in ("new_status", "error_msg"))

    row = _run(pool.fetchrow(
        "SELECT status, error_msg, last_error, acct_wait_since, "
        "       finished_at IS NOT NULL AS finished, result "
        "FROM operation_queue WHERE id=$1", op_id))
    assert row["status"] == "partial" == status, (
        f"операция сделала 203 цели из 380 и закрыта как {row['status']!r}")
    assert row["finished"] and row["acct_wait_since"] is None
    assert row["error_msg"] == msg and row["last_error"] == msg
    assert "мин" in msg and "повтор" in msg.lower(), msg
    res = json.loads(row["result"]) if isinstance(row["result"], str) else row["result"]
    assert res and res.get("ok") == 203 and res.get("status") == "partial", res


def test_dead_letter_does_not_touch_a_row_someone_else_closed(pool):
    from services import recovery_engine

    op_id = _run(_op(pool, status="cancelled"))
    assert _run(recovery_engine._queue_recovery(pool, None, OWNER)) == []
    assert _run(pool.fetchval(
        "SELECT status FROM operation_queue WHERE id=$1", op_id)) == "cancelled"


def test_closed_targets_counts_the_whole_family(pool):
    from services import operation_bus as obus

    parent = _run(_op(pool, status="partial"))
    _run(_journal(pool, parent, 203))
    child = _run(_op(pool, status="partial", params={"retry_of_op": parent}))
    _run(_journal(pool, child, 100, start=203))
    # повтор той же цели ошибкой закрытой не делает
    _run(_journal(pool, child, 1, start=0, status="error"))

    assert _run(obus.closed_targets_count(pool, child)) == 303, (
        "повтор не видит работу предка — размер остатка будет завышен")


def test_retry_is_sized_by_the_remaining_work(pool):
    from services import operation_bus as obus

    # find_contact — тип БЕЗ точечного повтора по целям, то есть путь «операция
    # целиком», где и считается остаток.
    op_id = _run(_op(pool, status="partial", op_type="find_contact",
                     params={"targets": ["a"], "repeat_interval_min": 60}))
    _run(_journal(pool, op_id, 203))

    res = _run(obus.resubmit_one(pool, OWNER, op_id))
    assert res["ok"], res
    new_row = _run(pool.fetchrow(
        "SELECT total_items, params, status FROM operation_queue WHERE id=$1",
        res["op_id"]))
    assert new_row["total_items"] == 177, (
        f"повтор встал на размер предка, а не на остаток: {new_row['total_items']}")
    params = (json.loads(new_row["params"]) if isinstance(new_row["params"], str)
              else new_row["params"])
    assert params.get("retry_of_op") == op_id
    assert "repeat_interval_min" not in params, "повтор склонировал расписание"
    assert new_row["status"] == "pending"


def test_retry_refuses_when_the_journal_covers_everything(pool):
    from services import operation_bus as obus

    op_id = _run(_op(pool, status="partial", op_type="find_contact", total=50,
                     params={"targets": ["a"]}))
    _run(_journal(pool, op_id, 50))
    res = _run(obus.resubmit_one(pool, OWNER, op_id))
    assert res["ok"] is False and "закрыты" in res["reason"], res


def test_bulk_retry_takes_failed_and_partial_only(pool):
    from services import operation_bus as obus

    ids = {
        "partial": _run(_op(pool, status="partial", op_type="bulk_join")),
        "failed": _run(_op(pool, status="failed", op_type="bulk_join")),
        "done": _run(_op(pool, status="done", op_type="bulk_join")),
        "cancelled": _run(_op(pool, status="cancelled", op_type="bulk_join")),
        "publish": _run(_op(pool, status="failed", op_type="mass_publish")),
        "old": _run(_op(pool, status="failed", op_type="bulk_join",
                        age_min=60 * 48)),
    }
    res = _run(obus.resubmit_unfinished(pool, OWNER, hours=24))
    assert (res["retried"], res["skipped"]) == (2, 1), (res, ids)

    fresh = _run(pool.fetch(
        "SELECT params FROM operation_queue WHERE owner_id=$1 AND status='pending'",
        OWNER))
    parents = set()
    for r in fresh:
        p = json.loads(r["params"]) if isinstance(r["params"], str) else r["params"]
        parents.add(p.get("retry_of_op"))
    assert parents == {ids["partial"], ids["failed"]}, parents


def test_escalation_sees_unfinished_operations(pool):
    from services import recovery_engine

    op_id = _run(_op(pool, status="partial"))
    _run(pool.execute(
        "UPDATE operation_queue SET finished_at=now() - interval '5 minutes', "
        "       notified_at=NULL, error_msg='часть целей не взята' WHERE id=$1",
        op_id))
    actions = _run(recovery_engine._operation_recovery(pool, None, OWNER))
    assert [a.target_id for a in actions] == [op_id], (
        "недоведённая операция, исчерпавшая повторы, не эскалирована")


@pytest.mark.parametrize("pruned", [False, True])
def test_targeted_retry_does_not_queue_work_when_family_is_blocked(pool, pruned):
    from services import operation_bus

    original = _run(_op(pool, status="partial", op_type="bulk_seo_apply"))
    _run(_journal(pool, original, 1, status="error"))
    if pruned:
        _run(pool.execute(
            "UPDATE operation_queue SET journal_pruned=TRUE WHERE id=$1", original))
        reason = "уже убран"
        expected_children = 0
    else:
        _run(_op(pool, status="pending", op_type="bulk_seo_apply",
                 params={"retry_of_op": original}))
        reason = "уже идёт"
        expected_children = 1
    response = _run(operation_bus.submit_retry_failed(pool, OWNER, original))
    assert response["ok"] is False and response["code"] == 409
    assert reason in response["reason"]
    assert _run(pool.fetchval(
        "SELECT count(*) FROM operation_queue WHERE owner_id=$1 "
        "AND params->>'retry_of_op'=$2", OWNER, str(original))) == expected_children


@pytest.mark.parametrize("retry", [1, 3], ids=["resume", "exhausted"])
@pytest.mark.parametrize("change", [
    "started_at=now()",
    "claimed_by='synthetic-other-worker'",
    "retry_count=retry_count+1",
    "max_retries=max_retries+1",
    "done_items=done_items+1",
    "pause_requested=true",
    "status='cancelled'",
])
def test_queue_recovery_cannot_apply_a_stale_decision(pool, monkeypatch, retry, change):
    from services import op_worker, recovery_engine

    op_id = _run(_op(pool, retry=retry, age_min=600))
    _run(_journal(pool, op_id, 1))
    announced = []
    events = []

    async def announce(*args, **kwargs):
        announced.append(args)

    async def log_event(*args, **kwargs):
        events.append(args)

    class ChangeAfterScan:
        expected = None

        async def fetch(self, query, *args):
            rows = await pool.fetch(query, *args)
            if "AS stuck_minutes" not in query:
                return rows
            assert [row["id"] for row in rows] == [op_id]
            self.expected = await pool.fetchrow(
                f"UPDATE operation_queue SET {change} WHERE id=$1 RETURNING *", op_id)
            return rows

        def __getattr__(self, attr):
            return getattr(pool, attr)

    monkeypatch.setattr(op_worker, "_announce_op_outcome", announce)
    monkeypatch.setattr(recovery_engine, "_log_recovery_event", log_event)
    wrapped = ChangeAfterScan()
    actions = _run(recovery_engine._queue_recovery(wrapped, None, OWNER))
    assert wrapped.expected is not None, "the scan must see the stale candidate"
    row = _run(pool.fetchrow("SELECT * FROM operation_queue WHERE id=$1", op_id))
    assert dict(row) == dict(wrapped.expected), "recovery changed the new state"
    assert actions == [] and announced == [] and events == []


def test_legacy_null_retry_budget_counter_is_incremented_once(pool):
    from services import recovery_engine

    op_id = _run(_op(pool, retry=None, age_min=600))
    actions = _run(recovery_engine._queue_recovery(pool, None, OWNER))
    assert len(actions) == 1 and actions[0].action == "resume"
    row = _run(pool.fetchrow(
        "SELECT status, retry_count, scheduled_for > now() AS deferred, "
        "started_at, acct_wait_since FROM operation_queue WHERE id=$1", op_id))
    assert dict(row) == {"status": "pending", "retry_count": 1, "deferred": True,
                         "started_at": None, "acct_wait_since": None}
    assert _run(recovery_engine._queue_recovery(pool, None, OWNER)) == []


@pytest.mark.parametrize("retry", [1, 3], ids=["resume", "exhausted"])
def test_two_recovery_ticks_only_commit_one_decision(pool, monkeypatch, retry):
    from services import op_worker, recovery_engine

    op_id = _run(_op(pool, retry=retry, age_min=600))
    _run(_journal(pool, op_id, 1))
    announcements = []
    events = []

    async def announce(*args, **kwargs):
        announcements.append(args)

    async def event(_pool, action):
        events.append(action)

    class BothObserved:
        arrived = 0
        ready = None

        def __init__(self):
            self.ready = asyncio.Event()

        async def fetch(self, query, *args):
            rows = await pool.fetch(query, *args)
            if "AS stuck_minutes" in query:
                assert [row["id"] for row in rows] == [op_id]
                self.arrived += 1
                if self.arrived == 2:
                    self.ready.set()
                await asyncio.wait_for(self.ready.wait(), 3)
            return rows

        def __getattr__(self, attr):
            return getattr(pool, attr)

    async def run_both():
        wrapped = BothObserved()
        return await asyncio.wait_for(asyncio.gather(*(
            recovery_engine._queue_recovery(wrapped, None, OWNER) for _ in range(2)
        )), 5)

    monkeypatch.setattr(op_worker, "_announce_op_outcome", announce)
    monkeypatch.setattr(recovery_engine, "_log_recovery_event", event)
    results = _run(run_both())
    assert sorted(map(len, results)) == [0, 1] and len(events) == 1
    row = _run(pool.fetchrow("SELECT status, retry_count FROM operation_queue WHERE id=$1", op_id))
    assert dict(row) == ({"status": "partial", "retry_count": 3} if retry == 3
                         else {"status": "pending", "retry_count": 2})
    assert len(announcements) == int(retry == 3)


def _finish_for_review(pool, op_id, *, age=5):
    _run(pool.execute(
        "UPDATE operation_queue SET finished_at=now()-make_interval(mins=>$2), "
        "error_msg='test-sensitive-detail', last_error='test-sensitive-detail' "
        "WHERE id=$1", op_id, age))


def test_unfinished_recovery_is_a_durable_observation_not_a_notification(pool):
    from services import recovery_engine

    op_id = _run(_op(pool, status="partial"))
    _finish_for_review(pool, op_id)
    before = _run(pool.fetchrow("SELECT q.*, xmin::text AS version FROM operation_queue q WHERE id=$1", op_id))
    actions = _run(recovery_engine._operation_recovery(pool, None, OWNER))
    after = _run(pool.fetchrow("SELECT q.*, xmin::text AS version FROM operation_queue q WHERE id=$1", op_id))
    assert dict(after) == dict(before), "a report must not mutate the original queue row"
    assert [(a.target_id, a.action, a.status, a.outcome) for a in actions] == [
        (op_id, "report_unfinished", "observed", {"notification": "not_sent", "restored": False})
    ]
    rows = _run(recovery_engine.get_recent_recovery_events(pool, OWNER))
    stored = next(r for r in rows if r["target_id"] == op_id)
    assert stored["action"] == "report_unfinished" and stored["status"] == "observed"
    assert "test-sensitive-detail" not in str(stored)
    assert _run(recovery_engine.get_recent_recovery_events(pool, OWNER + 1)) == []
    assert _run(recovery_engine._operation_recovery(pool, None, OWNER)) == []


def test_unfinished_observations_page_past_already_reported_and_exclude_ineligible(pool):
    from services import recovery_engine

    ids = [_run(_op(pool, status="partial" if i % 2 else "failed")) for i in range(6)]
    for i, op_id in enumerate(ids):
        _finish_for_review(pool, op_id, age=2+i)
    for status in ("done", "cancelled", "pending"):
        invalid = _run(_op(pool, status=status))
        _finish_for_review(pool, invalid)
    not_exhausted = _run(_op(pool, status="failed", retry=2))
    _finish_for_review(pool, not_exhausted)
    expired = _run(_op(pool, status="failed"))
    _finish_for_review(pool, expired, age=70)
    future = _run(_op(pool, status="failed"))
    _finish_for_review(pool, future, age=-5)
    pending_receipt = _run(_op(pool, status="failed"))
    _finish_for_review(pool, pending_receipt)
    _run(pool.execute(
        "UPDATE operation_queue SET dead_letter_receipt_due_at=now() WHERE id=$1",
        pending_receipt))
    assert [a.target_id for a in _run(recovery_engine._operation_recovery(pool,None,OWNER))] == ids[:5]
    assert [a.target_id for a in _run(recovery_engine._operation_recovery(pool,None,OWNER))] == ids[5:]
    assert _run(recovery_engine._operation_recovery(pool,None,OWNER)) == []


def test_parallel_unfinished_review_has_one_durable_observation(pool):
    from services import recovery_engine

    op_id = _run(_op(pool, status="failed"))
    _finish_for_review(pool, op_id)

    async def run_both():
        return await asyncio.gather(*(
            recovery_engine._operation_recovery(pool, None, OWNER) for _ in range(2)
        ))

    actions = _run(run_both())
    assert sorted(map(len, actions)) == [0, 1]
    events = _run(pool.fetch(
        "SELECT id FROM recovery_events WHERE owner_id=$1 AND target_id=$2 AND action='report_unfinished'",
        OWNER, op_id))
    assert len(events) == 1


def test_contended_terminal_operation_is_observed_only_when_stable(pool):
    from services import recovery_engine

    op_id = _run(_op(pool, status="partial"))
    _finish_for_review(pool, op_id)

    async def race():
        async with pool.acquire() as c, c.transaction():
            await c.fetchval("SELECT id FROM operation_queue WHERE id=$1 FOR UPDATE", op_id)
            assert await asyncio.wait_for(recovery_engine._operation_recovery(pool, None, OWNER), 2) == []
            await c.execute("UPDATE operation_queue SET status='done' WHERE id=$1", op_id)
        assert await recovery_engine._operation_recovery(pool, None, OWNER) == []
        assert await pool.fetchval("SELECT count(*) FROM recovery_events WHERE target_id=$1", op_id) == 0

    _run(race())


def test_rejected_report_does_not_claim_success_and_retries_on_next_tick(pool):
    from services import recovery_engine

    op_id = _run(_op(pool, status="partial"))
    _finish_for_review(pool, op_id)
    name = "test_operation_observation_write_reject"
    _run(pool.execute(
        f"ALTER TABLE recovery_events ADD CONSTRAINT {name} "
        "CHECK (action <> 'report_unfinished') NOT VALID"))
    try:
        assert _run(recovery_engine._operation_recovery(pool, None, OWNER)) == []
        manual = _run(recovery_engine._operation_recovery(pool, None, OWNER, report_trigger="manual"))
        assert [(a.action, a.target_id, a.status) for a in manual] == [
            ("report_unavailable", None, "failed")
        ]
        assert _run(pool.fetchval(
            "SELECT count(*) FROM recovery_events WHERE owner_id=$1 AND target_id=$2",
            OWNER, op_id)) == 0
        assert _run(pool.fetchval("SELECT notified_at FROM operation_queue WHERE id=$1", op_id)) is None
    finally:
        _run(pool.execute(f"ALTER TABLE recovery_events DROP CONSTRAINT {name}"))
    actions = _run(recovery_engine._operation_recovery(pool, None, OWNER, report_trigger="manual"))
    assert [a.target_id for a in actions] == [op_id]
    assert _run(pool.fetchval(
        "SELECT trigger FROM recovery_events WHERE owner_id=$1 AND target_id=$2",
        OWNER, op_id)) == "manual"


def test_lost_commit_ack_never_duplicates_observation(pool):
    from contextlib import asynccontextmanager

    from services import recovery_engine

    op_id = _run(_op(pool, status="failed"))
    _finish_for_review(pool, op_id)

    class LostAcknowledgement:
        @asynccontextmanager
        async def acquire(self):
            async with pool.acquire() as connection:
                class Transaction:
                    def __getattr__(self, name):
                        return getattr(connection, name)

                    @asynccontextmanager
                    async def transaction(self, **options):
                        async with connection.transaction(**options):
                            yield
                        raise ConnectionError("synthetic lost commit acknowledgement")
                yield Transaction()

    assert _run(recovery_engine._operation_recovery(LostAcknowledgement(), None, OWNER)) == []
    assert _run(recovery_engine._operation_recovery(pool, None, OWNER)) == []
    assert _run(pool.fetchval(
        "SELECT count(*) FROM recovery_events WHERE owner_id=$1 AND target_id=$2 AND status='observed'",
        OWNER, op_id)) == 1


def test_observation_owner_partition_and_new_terminal_attempt(pool):
    from services import recovery_engine

    original = _run(_op(pool, status="failed"))
    foreign = _run(_op(pool, status="partial"))
    other = OWNER + 101
    _finish_for_review(pool, original)
    _finish_for_review(pool, foreign)
    _run(pool.execute("UPDATE operation_queue SET owner_id=$2 WHERE id=$1", foreign, other))
    try:
        assert [r.target_id for r in _run(recovery_engine._operation_recovery(pool, None, OWNER))] == [original]
        assert [r.target_id for r in _run(recovery_engine._operation_recovery(pool, None, other))] == [foreign]
        _run(pool.execute(
            "UPDATE operation_queue SET started_at=started_at + interval '10 seconds', "
            "retry_count=retry_count+1 WHERE id=$1", original))
        assert [r.target_id for r in _run(recovery_engine._operation_recovery(pool, None, OWNER))] == [original]
        assert _run(recovery_engine._operation_recovery(pool, None, OWNER)) == []
    finally:
        _run(pool.execute("DELETE FROM recovery_events WHERE owner_id=$1 AND target_id=$2", other, foreign))
        _run(pool.execute("DELETE FROM operation_queue WHERE owner_id=$1 AND id=$2", other, foreign))


@pytest.mark.parametrize("retry", [1, 3], ids=["park", "close"])
@pytest.mark.parametrize("heartbeat", ["current", "old", "missing", "forced_snapshot"])
def test_owner_recovery_does_not_take_another_workers_claim(pool, monkeypatch, retry, heartbeat):
    """This fallback cannot decide for a foreign executor, even with an old heartbeat."""
    from unittest.mock import AsyncMock

    from services import op_worker, recovery_engine

    foreign = "synthetic-recovery-other-worker"
    op_id = _run(_op(pool, op_type="check_accounts_health", retry=retry, age_min=600))
    _run(pool.execute("UPDATE operation_queue SET claimed_by=$2 WHERE id=$1", op_id, foreign))
    if heartbeat in ("current", "old"):
        _run(pool.execute(
            "INSERT INTO process_heartbeats(worker_id,last_seen) "
            "VALUES($1,now()-make_interval(secs=>$2)) ON CONFLICT(worker_id) DO UPDATE "
            "SET last_seen=excluded.last_seen", foreign,
            0.0 if heartbeat == "current" else 60.0 * 60))
    announced, logged = AsyncMock(), AsyncMock()
    monkeypatch.setattr(op_worker, "_announce_op_outcome", announced)
    monkeypatch.setattr(recovery_engine, "_log_recovery_event", logged)

    class Witness:
        forced = False

        def __getattr__(self, name):
            return getattr(pool, name)

        async def fetch(self, sql, *args, **kwargs):
            rows = await pool.fetch(sql, *args, **kwargs)
            if heartbeat == "forced_snapshot" and "AS stuck_minutes" in sql:
                # The write independently protects the matching row even if an
                # old read source hands this runner a foreign observation.
                self.forced = True
                return [await pool.fetchrow(
                    "SELECT *, 600 AS stuck_minutes FROM operation_queue WHERE id=$1", op_id)]
            return rows

    try:
        witness = Witness()
        original = _run(pool.fetchrow("SELECT * FROM operation_queue WHERE id=$1", op_id))
        actions = _run(recovery_engine._queue_recovery(witness, None, OWNER))
        after = _run(pool.fetchrow("SELECT * FROM operation_queue WHERE id=$1", op_id))
        assert witness.forced == (heartbeat == "forced_snapshot")
        assert dict(after) == dict(original)
        assert actions == []
        announced.assert_not_awaited()
        logged.assert_not_awaited()
    finally:
        _run(pool.execute("DELETE FROM process_heartbeats WHERE worker_id=$1", foreign))


@pytest.mark.parametrize("retry", [1, 3], ids=["budget-left", "budget-exhausted"])
def test_orphaned_owner_pause_keeps_progress_and_schedule(pool, monkeypatch, retry):
    from unittest.mock import AsyncMock
    from services import op_owner_controls, op_worker, recovery_engine

    op_id = _run(_op(pool, op_type="check_accounts_health", retry=retry, age_min=600,
                     total=2, done=1))
    _run(_journal(pool, op_id, 1))
    schedule = _run(pool.fetchval(
        "UPDATE operation_queue SET scheduled_for=now()+interval '2 hours' "
        "WHERE id=$1 RETURNING scheduled_for", op_id))
    accepted, _ = _run(op_owner_controls.pause(pool, op_id, OWNER))
    assert accepted and _run(pool.fetchval(
        "SELECT pause_requested FROM operation_queue WHERE id=$1", op_id)) is True
    announced, logged = AsyncMock(), AsyncMock()
    monkeypatch.setattr(op_worker, "_announce_op_outcome", announced)
    monkeypatch.setattr(recovery_engine, "_log_recovery_event", logged)

    # No worker is registered for this old attempt. The sweep must not replace
    # the owner pause with a retry (or a terminal result) based on its budget.
    actions = _run(recovery_engine._queue_recovery(pool, None, OWNER))
    row = _run(pool.fetchrow(
        "SELECT status,pause_requested,retry_count,done_items,total_items,scheduled_for,"
        "started_at,finished_at,result,acct_wait_since FROM operation_queue WHERE id=$1", op_id))
    assert dict(row) == {
        "status": "paused", "pause_requested": False, "retry_count": retry,
        "done_items": 1, "total_items": 2, "scheduled_for": schedule,
        "started_at": None, "finished_at": None, "result": None, "acct_wait_since": None,
    }
    assert len(actions) == 1 and actions[0].action == "pause"
    assert actions[0].outcome["new_status"] == "paused"
    assert _run(recovery_engine._queue_recovery(pool, None, OWNER)) == []
    assert _run(pool.fetchval("SELECT count(*) FROM operation_log WHERE op_id=$1", op_id)) == 1
    announced.assert_not_awaited()
    logged.assert_awaited_once()

    assert _run(op_owner_controls.resume(pool, op_id, OWNER))[0]
    resumed = _run(pool.fetchrow(
        "SELECT status,retry_count,done_items,scheduled_for FROM operation_queue WHERE id=$1", op_id))
    assert tuple(resumed) == ("pending", retry, 1, schedule)


def test_orphaned_owner_pause_does_not_override_withdrawal_after_read(pool, monkeypatch):
    from unittest.mock import AsyncMock
    from services import op_owner_controls, op_worker, recovery_engine

    op_id = _run(_op(pool, op_type="check_accounts_health", retry=3, age_min=600,
                     total=2, done=1))
    assert _run(op_owner_controls.pause(pool, op_id, OWNER))[0]

    class WithdrawAfterObservation:
        def __getattr__(self, name):
            return getattr(pool, name)

        async def fetch(self, sql, *args):
            rows = await pool.fetch(sql, *args)
            if "AS stuck_minutes" in sql:
                assert [row["id"] for row in rows] == [op_id]
                assert rows[0]["pause_requested"] is True
                assert (await op_owner_controls.resume(pool, op_id, OWNER))[0]
            return rows

    announced, logged = AsyncMock(), AsyncMock()
    monkeypatch.setattr(op_worker, "_announce_op_outcome", announced)
    monkeypatch.setattr(recovery_engine, "_log_recovery_event", logged)
    assert _run(recovery_engine._queue_recovery(WithdrawAfterObservation(), None, OWNER)) == []
    row = _run(pool.fetchrow(
        "SELECT status,pause_requested,done_items FROM operation_queue WHERE id=$1", op_id))
    assert tuple(row) == ("running", False, 1)
    announced.assert_not_awaited()
    logged.assert_not_awaited()


@pytest.mark.parametrize("retry,expected", [(1, "pending"), (3, "failed")])
def test_owner_recovery_retains_authority_over_its_own_orphan(pool, monkeypatch, retry, expected):
    from unittest.mock import AsyncMock
    from services import op_worker, recovery_engine

    op_id = _run(_op(pool, op_type="check_accounts_health", retry=retry, age_min=600,
                     total=1, done=0))
    _run(pool.execute("UPDATE operation_queue SET claimed_by=$2 WHERE id=$1",
                      op_id, op_worker._WORKER_ID))
    announced, logged = AsyncMock(), AsyncMock()
    monkeypatch.setattr(op_worker, "_announce_op_outcome", announced)
    monkeypatch.setattr(recovery_engine, "_log_recovery_event", logged)
    actions = _run(recovery_engine._queue_recovery(pool, None, OWNER))
    assert len(actions) == 1 and actions[0].outcome["new_status"] == expected
    assert _run(pool.fetchval("SELECT status FROM operation_queue WHERE id=$1", op_id)) == expected
    assert announced.await_count == int(retry == 3)
    logged.assert_awaited_once()


@pytest.mark.parametrize("fail_write", [False, True], ids=["commit", "rollback"])
def test_owner_recovery_publishes_status_and_receipt_together(pool, monkeypatch, fail_write):
    from contextlib import asynccontextmanager
    from unittest.mock import AsyncMock
    from services import op_worker, recovery_engine

    op_id = _run(_op(pool, op_type="check_accounts_health", retry=3, age_min=600,
                     total=2, done=1))
    _run(_journal(pool, op_id, 1))
    announced, logged = AsyncMock(), AsyncMock()
    monkeypatch.setattr(op_worker, "_announce_op_outcome", announced)
    monkeypatch.setattr(recovery_engine, "_log_recovery_event", logged)
    snapshots = []

    class ConnectionWitness:
        def __init__(self, conn):
            self.conn = conn

        def __getattr__(self, name):
            return getattr(self.conn, name)

        async def execute(self, sql, *args):
            tag = await self.conn.execute(sql, *args)
            if "UPDATE operation_queue" in sql and "result=" in sql:
                snapshots.append(await pool.fetchrow(
                    "SELECT status, result FROM operation_queue WHERE id=$1", op_id))
                if fail_write:
                    raise OSError("synthetic lost response before commit")
            return tag

    class PoolWitness:
        def __getattr__(self, name):
            return getattr(pool, name)

        @asynccontextmanager
        async def acquire(self):
            async with pool.acquire() as conn:
                yield ConnectionWitness(conn)

    actions = _run(recovery_engine._queue_recovery(PoolWitness(), None, OWNER))
    assert [tuple(row) for row in snapshots] == [("running", None)]
    if fail_write:
        assert actions == []
        assert tuple(_run(pool.fetchrow(
            "SELECT status, result FROM operation_queue WHERE id=$1", op_id))) == ("running", None)
        announced.assert_not_awaited()
        logged.assert_not_awaited()
        actions = _run(recovery_engine._queue_recovery(pool, None, OWNER))
    stored = _run(pool.fetchrow("SELECT status, result FROM operation_queue WHERE id=$1", op_id))
    assert stored["status"] == "partial" and json.loads(stored["result"])["status"] == "partial"
    assert len(actions) == 1
    announced.assert_awaited_once()
    logged.assert_awaited_once()


@pytest.mark.parametrize("fault", [RuntimeError, asyncio.CancelledError])
def test_owner_recovery_does_not_commit_status_without_receipt(pool, monkeypatch, fault):
    from unittest.mock import AsyncMock
    from services import op_errors, op_worker, recovery_engine

    op_id = _run(_op(pool, op_type="check_accounts_health", retry=3, age_min=600,
                     total=2, done=1))
    _run(_journal(pool, op_id, 1))
    before = _run(pool.fetchrow("SELECT * FROM operation_queue WHERE id=$1", op_id))
    announced, logged = AsyncMock(), AsyncMock()
    monkeypatch.setattr(op_worker, "_announce_op_outcome", announced)
    monkeypatch.setattr(recovery_engine, "_log_recovery_event", logged)
    normalize = op_errors._normalize_result
    seen = []

    def abort(*args):
        seen.append(True)
        raise fault("synthetic interrupted receipt preparation")

    with monkeypatch.context() as patch:
        patch.setattr(op_errors, "_normalize_result", abort)
        if fault is asyncio.CancelledError:
            with pytest.raises(fault):
                _run(recovery_engine._queue_recovery(pool, None, OWNER))
        else:
            assert _run(recovery_engine._queue_recovery(pool, None, OWNER)) == []
    assert seen == [True]
    assert dict(_run(pool.fetchrow("SELECT * FROM operation_queue WHERE id=$1", op_id))) == dict(before)
    announced.assert_not_awaited()
    logged.assert_not_awaited()
    assert op_errors._normalize_result is normalize

    # The next ordinary tick keeps the same journal and can close exactly once.
    assert len(_run(recovery_engine._queue_recovery(pool, None, OWNER))) == 1
    assert _run(recovery_engine._queue_recovery(pool, None, OWNER)) == []
    row = _run(pool.fetchrow("SELECT status, result FROM operation_queue WHERE id=$1", op_id))
    assert row["status"] == "partial" and json.loads(row["result"])["ok"] == 1
    announced.assert_awaited_once()
    logged.assert_awaited_once()


def test_owner_recovery_does_not_turn_unreadable_journal_into_zero(pool, monkeypatch):
    from unittest.mock import AsyncMock
    from services import op_worker, recovery_engine

    op_id = _run(_op(pool, op_type="check_accounts_health", retry=3, age_min=600,
                     total=2, done=1))
    _run(_journal(pool, op_id, 1))
    before = _run(pool.fetchrow("SELECT * FROM operation_queue WHERE id=$1", op_id))
    announced, logged = AsyncMock(), AsyncMock()
    monkeypatch.setattr(op_worker, "_announce_op_outcome", announced)
    monkeypatch.setattr(recovery_engine, "_log_recovery_event", logged)

    original = op_worker._retrying_fetchrow
    injected = []

    async def unreadable(p, sql, *args, **kwargs):
        if "FROM operation_log" in sql:
            injected.append(True)
            raise OSError("synthetic journal read outage")
        return await original(p, sql, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(op_worker, "_retrying_fetchrow", unreadable)
        assert _run(recovery_engine._queue_recovery(pool, None, OWNER)) == []
    assert injected == [True]
    assert dict(_run(pool.fetchrow("SELECT * FROM operation_queue WHERE id=$1", op_id))) == dict(before)
    announced.assert_not_awaited()
    logged.assert_not_awaited()

    assert len(_run(recovery_engine._queue_recovery(pool, None, OWNER))) == 1
    row = _run(pool.fetchrow("SELECT status, result FROM operation_queue WHERE id=$1", op_id))
    assert row["status"] == "partial" and json.loads(row["result"])["ok"] == 1
    announced.assert_awaited_once()
    logged.assert_awaited_once()
