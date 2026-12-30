from __future__ import annotations

import pytest
from datetime import datetime, timezone
from services import virtual_layer


class DummyPool:
    def __init__(self, rows=None):
        self.rows = rows or []
        self.executed = []

    async def fetch(self, query, *args):
        return self.rows

    async def fetchrow(self, query, *args):
        return {"value": "warm"}

    async def execute(self, query, *args):
        self.executed.append((query, args))
        return "UPDATE 1"


@pytest.mark.asyncio
async def test_campaign_bot_cascade_recompute():
    pool = DummyPool([
        {"value": "hot", "expired": False, "c": 3},
    ])
    res = await virtual_layer.recompute_campaign_cascade(
        pool, owner_id=1, campaign_id=10, min_count=1, min_share=0.1
    )
    assert res == "hot"
    assert len(pool.executed) > 0
