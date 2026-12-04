"""No new deployment while an owned project already has one in flight."""
import asyncio
from datetime import datetime, timedelta, timezone
import os
from unittest.mock import AsyncMock

import asyncpg
import pytest

from services import operation_bus

DSN = os.getenv("INFRAGRAM_TEST_DSN")
pytestmark = pytest.mark.skipif(not DSN, reason="нужен PostgreSQL")


def test_one_active_deployment_even_after_client_dedup_expires(monkeypatch):
    monkeypatch.setattr(operation_bus, "_enforce_min_plan", AsyncMock(return_value=False))
    monkeypatch.setattr(operation_bus, "_enforce_immunity", AsyncMock())

    async def scenario():
        async with asyncpg.create_pool(DSN, min_size=2, max_size=12) as pool:
            owner, outsider = 20001, 20002
            params = {"instance_id": 527}
            async def status(op, value):
                await pool.execute(
                    "UPDATE operation_queue SET status=$2,created_at=now()-interval '18 minutes' WHERE id=$1",
                    op, value,
                )

            try:
                first = await operation_bus.submit(pool, owner, "deploy_network", params)
                for state in ("running", "paused", "scheduled", "waiting_approval"):
                    await status(first, state)
                    ids = await asyncio.gather(*(
                        operation_bus.submit(pool, owner, "deploy_network", params) for _ in range(8)
                    ))
                    assert ids == [first] * 8, state

                with pytest.raises(PermissionError, match="уже"):
                    await operation_bus.submit(pool, owner, "deploy_network", {**params, "account_id":5})
                with pytest.raises(PermissionError, match="уже"):
                    await operation_bus.submit(pool, owner, "deploy_network", params,
                                               scheduled_for=datetime.now(timezone.utc) + timedelta(hours=1))
                assert await pool.fetchval(
                    "SELECT count(*) FROM operation_queue WHERE owner_id=$1 AND op_type='deploy_network'", owner
                ) == 1
                assert await operation_bus.submit(pool, outsider, "deploy_network", params) != first
                assert await operation_bus.submit(pool, owner, "deploy_network", {"instance_id":528}) != first
                await status(first, "failed")
                assert await operation_bus.submit(pool, owner, "deploy_network", params) != first
            finally:
                await pool.execute("DELETE FROM operation_queue WHERE owner_id=ANY($1::bigint[])", [owner, outsider])
    asyncio.run(scenario())
