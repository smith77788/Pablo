"""Protect one committed queue admission per active owner/Farm job."""
import asyncio

import asyncpg
import pytest

from tests.isolated_migrated_pg import migrated_local_dsn  # noqa: F401


@pytest.mark.asyncio
async def test_farm_create_queue_admission_is_single_across_ui_and_runner(monkeypatch, migrated_local_dsn):
    from services import free_quota, op_status, op_submit_wake, operation_bus
    from services.organism import spine

    owner, other, job, second_job = 982063, 982064, 77104, 77105
    events, wakes, charged, refunded = [], [], [], []

    async def synthetic_paid_plan(pool, user_id, op_type, meta, **opts):
        assert user_id in {owner, other} and op_type == "farm_create"
        assert opts["consume_quota"] is True
        charged.append(user_id)
        return True

    async def refund(pool, user_id):
        refunded.append(user_id)

    async def local_allow(pool, user_id, op_type):
        assert user_id in {owner, other} and op_type == "farm_create"

    async def internal_event(pool, user_id, kind, data):
        assert kind == "op_queued"
        events.append(data["op_id"])

    monkeypatch.setattr(operation_bus, "_enforce_min_plan", synthetic_paid_plan)
    monkeypatch.setattr(operation_bus, "_enforce_immunity", local_allow)
    monkeypatch.setattr(free_quota, "refund", refund)
    monkeypatch.setattr(spine, "emit", internal_event)
    monkeypatch.setattr(op_submit_wake, "poke", lambda: wakes.append(True))

    async with asyncpg.create_pool(migrated_local_dsn, min_size=2, max_size=4) as pool:
        async def launch(user=owner, jid=job, *, scheduled=False):
            params = {"job_id": jid, "scheduled": True} if scheduled else {"job_id": jid}
            return await operation_bus.submit(pool, user, "farm_create", params)

        ui, runner = await asyncio.gather(launch(), launch(scheduled=True))
        assert ui == runner
        assert events == [ui]
        assert wakes == [True]
        assert await pool.fetchval("SELECT count(*) FROM operation_queue") == 1

        for status in sorted(op_status.IN_FLIGHT):
            await pool.execute(
                """UPDATE operation_queue
                     SET status=$2, created_at=now()-interval '1 hour' WHERE id=$1""",
                ui, status,
            )
            assert await launch(scheduled=True) == ui
        assert events == [ui]
        assert wakes == [True]

        assert await launch(user=other) != ui
        assert await launch(jid=second_job) != ui
        await pool.execute("UPDATE operation_queue SET status='cancelled' WHERE id=$1", ui)
        next_ui, next_runner = await asyncio.gather(launch(), launch(scheduled=True))
        assert next_ui == next_runner != ui
        assert len(events) == len(wakes) == 4
        assert await pool.fetchval("SELECT count(*) FROM operation_queue") == 4
        assert len(charged) - len(refunded) == 4
        assert all(user == owner for user in refunded)

        async def blocked_plan(*args, **kwargs):
            raise operation_bus.PlanRequiredError("farm_create", "pro")

        monkeypatch.setattr(operation_bus, "_enforce_min_plan", blocked_plan)
        with pytest.raises(operation_bus.PlanRequiredError):
            await launch()
        assert await pool.fetchval("SELECT count(*) FROM operation_queue") == 4
