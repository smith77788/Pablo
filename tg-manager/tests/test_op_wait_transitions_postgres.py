"""Prove the actual nonterminal queue writes without running an operation."""
import asyncio
import os
from urllib.parse import urlsplit

import asyncpg
import pytest

from services import op_status, op_worker as worker

DSN = os.environ.get("INFRAGRAM_TEST_DSN")
pytestmark = pytest.mark.skipif(not DSN, reason="local PostgreSQL fixture required")


@pytest.mark.parametrize("gate", ["dispatch", "project"])
@pytest.mark.parametrize("pause,needs_approval,delay,expected", [
    (True, True, True, "paused"),
    (False, True, True, "waiting_approval"),
    (False, False, True, "pending"),
])
def test_wait_writes_release_exact_attempt_without_announcing(gate, pause, needs_approval, delay, expected, monkeypatch):
    assert urlsplit(DSN).hostname in {"127.0.0.1", "::1", "localhost"}
    from unittest.mock import AsyncMock

    announce = AsyncMock()
    handler = AsyncMock(side_effect=AssertionError("no side effect during a wait"))
    monkeypatch.setattr(worker, "_announce_op_outcome", announce)

    async def run():
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        owner = 9960001
        try:
            row = await pool.fetchrow(
                """INSERT INTO operation_queue(owner_id,op_type,status,claimed_by,started_at,
                   pause_requested,requires_approval,scheduled_for)
                   VALUES($1,'deploy_network','running',$2,now(),$3,$4,
                          CASE WHEN $5 THEN now()+interval '1 hour' END)
                   RETURNING id,started_at""",
                owner, worker._WORKER_ID, pause, needs_approval, delay,
            )
            op, epoch = row["id"], row["started_at"]
            if gate == "dispatch":
                assert not await worker._admit_claimed_dispatch(
                    pool, {"id": op, "owner_id": owner, "dispatch_claimed_at": epoch},
                )
            else:
                with pytest.raises(worker._ProjectAttemptStopped):
                    await worker._project_effect_gate(pool, op, owner, epoch, handler)
            out = await pool.fetchrow(
                "SELECT status,finished_at,started_at,claimed_by FROM operation_queue WHERE id=$1", op,
            )
            assert tuple(out) == (expected, None, None, None)
            assert expected in op_status.IN_FLIGHT
            announce.assert_not_awaited()
            handler.assert_not_awaited()
        finally:
            await pool.execute("DELETE FROM operation_queue WHERE owner_id=$1", owner)
            await pool.close()

    asyncio.run(run())
