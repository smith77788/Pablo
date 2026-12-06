"""A failed admission read must not forget a late owner control."""
import asyncio

import pytest

from services import op_worker
from tests.test_restriction_cleanup_postgres import OWNER, _run, pytestmark

__all__ = ["pytestmark"]


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        ("paused", "paused"),
        ("approval", "waiting_approval"),
        ("both", "paused"),
        ("schedule", "pending"),
        ("cancel", "cancelled"),
        ("successor", "running"),
    ],
)
def test_dispatch_read_failure_respects_latest_owner_control(change, expected):
    updates = {
        "paused": "pause_requested=TRUE",
        "approval": "requires_approval=TRUE",
        "both": "pause_requested=TRUE,requires_approval=TRUE",
        "schedule": "scheduled_for=now()+interval '1 hour'",
        "cancel": "status='cancelled'",
        "successor": "started_at=started_at+interval '1 second'",
    }

    async def scenario(pool, _):
        row = await pool.fetchrow(
            """INSERT INTO operation_queue(owner_id,op_type,status,claimed_by,started_at,last_error)
               VALUES($1,'deploy_network','running',$2,now(),'previous diagnostic')
               RETURNING id,started_at""",
            OWNER, op_worker._WORKER_ID,
        )
        op = row["id"]

        class AdmissionReadFails:
            def acquire(self):
                raise OSError("fixture: admission read unavailable")

            async def execute(self, sql, *args):
                # Simulate a newer owner action arriving after the failed read
                # and before the fallback has an opportunity to write.
                await pool.execute(
                    f"UPDATE operation_queue SET {updates[change]} WHERE id=$1 AND owner_id=$2",
                    op, OWNER,
                )
                return await pool.execute(sql, *args)

        assert not await op_worker._admit_claimed_dispatch(
            AdmissionReadFails(), {"id": op, "owner_id": OWNER, "dispatch_claimed_at": row["started_at"]},
        )
        result = await pool.fetchrow(
            """SELECT status,started_at,claimed_by,last_error,
                      scheduled_for>now()+interval '55 minutes' AS schedule_kept
               FROM operation_queue WHERE id=$1 AND owner_id=$2""",
            op, OWNER,
        )
        assert result["status"] == expected
        assert result["last_error"] == "previous diagnostic"
        if change in ("cancel", "successor"):
            assert result["claimed_by"] == op_worker._WORKER_ID
            assert result["started_at"] is not None
            if change == "successor":
                assert result["started_at"] > row["started_at"]
        else:
            assert result["claimed_by"] is None and result["started_at"] is None
        if change == "schedule":
            assert result["schedule_kept"]

    asyncio.run(_run(scenario))
