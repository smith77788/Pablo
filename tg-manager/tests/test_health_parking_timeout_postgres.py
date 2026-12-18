"""Повтор SQL-парковки сохраняет владельца, прогресс и уже записанный итог."""
import asyncpg
import pytest

from tests.isolated_migrated_pg import migrated_local_dsn  # noqa: F401


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["before", "committed", "owner_resumed", "persistent"])
async def test_parking_timeout_preserves_state_and_owner(migrated_local_dsn, monkeypatch, failure):
    from services import op_worker as worker

    metrics = []
    monkeypatch.setattr(worker, "_reliability_metric", lambda *a, **kw: metrics.append((a, kw)))
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=3) as pool:
        ids = await pool.fetch(
            """INSERT INTO operation_queue
                 (owner_id, op_type, status, params, total_items, done_items,
                  pause_requested, started_at, claimed_by, result, revive_count)
               VALUES (901, 'check_accounts_health', 'running', '{}'::jsonb, 7, 2,
                       TRUE, now()-interval '2 days', 'stopped', '{"retained":true}'::jsonb, 1),
                      (902, 'check_accounts_health', 'running', '{}'::jsonb, 7, 2,
                       TRUE, now()-interval '2 days', 'foreign', '{}'::jsonb, 0),
                      (901, 'check_accounts_health', 'done', '{}'::jsonb, 7, 7,
                       TRUE, NULL, NULL, '{}'::jsonb, 0)
               RETURNING id""")
        own, foreign, completed = [r["id"] for r in ids]

        class TimeoutPool:
            def __init__(self):
                self.calls = 0
                self.results = []

            async def execute(self, query, *args):
                self.calls += 1
                if self.calls == 1 or failure == "persistent":
                    if failure == "committed":
                        self.results.append(await pool.execute(query, *args))
                    if failure == "owner_resumed":
                        await pool.execute(
                            "UPDATE operation_queue SET pause_requested=FALSE WHERE id=$1", own)
                    raise TimeoutError()
                result = await pool.execute(query, *args)
                self.results.append(result)
                return result

        flaky = TimeoutPool()
        await worker._park_stale_health_owner_intent(flaky, "owner_id=$1", 901)
        assert flaky.calls == 2
        row = await pool.fetchrow(
            "SELECT status,done_items,revive_count,result->>'retained' AS retained "
            "FROM operation_queue WHERE id=$1", own)
        expected = "running" if failure in {"persistent", "owner_resumed"} else "paused"
        assert tuple(row.values()) == (expected, 2, 1, "true")
        assert await pool.fetchval("SELECT status FROM operation_queue WHERE id=$1", foreign) == "running"
        assert await pool.fetchval("SELECT status FROM operation_queue WHERE id=$1", completed) == "done"
        assert len(metrics) == (1 if failure == "persistent" else 0)
        if failure == "committed":
            assert flaky.results == ["UPDATE 1", "UPDATE 0"]


@pytest.mark.asyncio
@pytest.mark.parametrize("repair", ["startup", "watchdog"])
async def test_failed_parking_does_not_requeue_owner_paused_health(
        migrated_local_dsn, monkeypatch, repair):
    from services import op_worker as worker

    monkeypatch.setattr(worker, "sharded_mode", lambda: False)
    metrics = []
    monkeypatch.setattr(worker, "_reliability_metric", lambda *a, **kw: metrics.append((a, kw)))
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=3) as pool:
        own = await pool.fetchval(
            """INSERT INTO operation_queue
                 (owner_id,op_type,status,params,total_items,done_items,pause_requested,
                  started_at,revive_count,result)
               VALUES (901,'check_accounts_health','running','{}'::jsonb,7,2,TRUE,
                       now()-interval '2 days',$1,'{"retained":true}'::jsonb)
               RETURNING id""", worker._MAX_REVIVES)
        control = await pool.fetchval(
            """INSERT INTO operation_queue
                 (owner_id,op_type,status,params,started_at)
               VALUES (902,'check_accounts_health','running','{}'::jsonb,
                       now()-interval '2 days') RETURNING id""")

        class ParkingUnavailable:
            calls = 0

            def __getattr__(self, name):
                return getattr(pool, name)

            async def execute(self, query, *args, **kwargs):
                if query.startswith(worker._PARK_STALE_HEALTH_SQL):
                    self.calls += 1
                    raise TimeoutError()
                return await pool.execute(query, *args, **kwargs)

        broken = ParkingUnavailable()
        runner = worker._reset_stale_running if repair == "startup" else worker._watchdog_stale
        await runner(broken)
        assert broken.calls == 2
        row = await pool.fetchrow(
            "SELECT status,done_items,revive_count,result->>'retained' "
            "FROM operation_queue WHERE id=$1", own)
        assert tuple(row.values()) == ("running", 2, worker._MAX_REVIVES, "true")
        assert await pool.fetchval("SELECT status FROM operation_queue WHERE id=$1", control) == "pending"
        assert any(kw == {"where": "park_stale_health_owner_intent"} for _a, kw in metrics)
