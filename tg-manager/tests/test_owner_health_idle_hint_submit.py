"""The owner-health advisory only follows a newly committed, direct quick check."""
from __future__ import annotations

import json
import os
import sys
from contextlib import asynccontextmanager
from types import ModuleType
from unittest.mock import AsyncMock

import asyncpg
import pytest

from services import operation_bus
from services.organism import spine

OP = "check_accounts_health"
NORMAL = {"account_ids": [101, 102], "check_spambot": False}
DSN = os.getenv("INFRAGRAM_TEST_DSN")


class FakePool:
    def __init__(self, *, reused=None, commit_fails=False, release_fails=False, outer=False):
        self.reused = reused
        self.commit_fails = commit_fails
        self.release_fails = release_fails
        self.committed = False
        self.in_transaction = outer
        self.acquired = False
        self.stored_params = None

    @asynccontextmanager
    async def acquire(self):
        self.acquired = True
        try:
            yield self
        finally:
            self.acquired = False
        if self.release_fails:
            raise RuntimeError("connection release failed")

    @asynccontextmanager
    async def transaction(self):
        outer = self.in_transaction
        self.in_transaction = True
        try:
            yield
            if self.commit_fails:
                raise RuntimeError("commit failed")
            self.committed = not outer
        finally:
            self.in_transaction = outer

    def is_in_transaction(self):
        return self.in_transaction

    async def execute(self, query, *_):
        assert "pg_advisory_xact_lock" in query

    async def fetchval(self, query, *_):
        assert "FROM operation_queue" in query
        return self.reused

    async def fetchrow(self, query, _owner, _kind, params, *_):
        assert "INSERT INTO operation_queue" in query
        assert not self.committed and self.in_transaction
        self.stored_params = json.loads(params)
        return {"id": 77}


@pytest.fixture
def offers(monkeypatch):
    for name in ("_enforce_min_plan", "_enforce_immunity"):
        monkeypatch.setattr(operation_bus, name, AsyncMock(return_value=False))
    monkeypatch.setattr(spine, "emit", AsyncMock())
    module = ModuleType("services.owner_health_hint")
    recorded = []

    def offer(op_id, *, pool):
        assert any(call.args[2] == "op_queued" for call in spine.emit.await_args_list)
        if isinstance(pool, FakePool):
            assert pool.committed and not pool.acquired and not pool.in_transaction
        recorded.append((op_id, pool))

    module.offer = offer
    monkeypatch.setitem(sys.modules, "services.owner_health_hint", module)
    return recorded, module


@pytest.mark.asyncio
@pytest.mark.parametrize("explicit_owner_scope", [False, True])
async def test_quick_check_hints_once_postcommit(offers, explicit_owner_scope):
    records, _ = offers
    params = {**NORMAL, **({"cross_owner": False} if explicit_owner_scope else {})}
    pool = FakePool()
    assert await operation_bus.submit(pool, 42, OP, params, total_items=2) == 77
    assert records == [(77, pool)]
    assert pool.stored_params == params


@pytest.mark.asyncio
@pytest.mark.parametrize("params,count,kind,options", [
    (NORMAL, 2, OP, {"bypass_plan_check": True}),
    (NORMAL, 2, OP, {"scheduled_for": "2030-01-01T00:00:00Z"}),
    (NORMAL, 2, OP, {"template_id": 1}),
    (NORMAL, 2, OP, {"max_retries": 1}),
    (NORMAL, 2, OP, {"replay_presence_creation": True}),
    (NORMAL, 2, OP, {"geo_series_step": ("unexpected", 1)}),
    (NORMAL, 2, "scan_owned_resources", {}),
    ({**NORMAL, "check_spambot": True}, 2, OP, {}),
    ({**NORMAL, "check_spambot": 0}, 2, OP, {}),
    ({"account_ids": [1, 2]}, 2, OP, {}),
    ({**NORMAL, "cross_owner": True}, 2, OP, {}),
    ({**NORMAL, "cross_owner": 0}, 2, OP, {}),
    ({**NORMAL, "cross_owner": None}, 2, OP, {}),
    ({**NORMAL, "cross_owner": "false"}, 2, OP, {}),
    ({**NORMAL, "chain_from": 1}, 2, OP, {}),
    ({**NORMAL, "requires_approval": False}, 2, OP, {}),
    ({**NORMAL, "custom_execution": True}, 2, OP, {}),
    ({**NORMAL, "account_ids": []}, 0, OP, {}),
    ({**NORMAL, "account_ids": [1] * 33}, 33, OP, {}),
    ({**NORMAL, "account_ids": [1, 2**63]}, 2, OP, {}),
    ({**NORMAL, "account_ids": [1, "2"]}, 2, OP, {}),
    ({**NORMAL, "account_ids": [1, True]}, 2, OP, {}),
    ({**NORMAL, "account_ids": [1, -2]}, 2, OP, {}),
    (NORMAL, 1, OP, {}),
])
async def test_only_canonical_immediate_quick_owner_check_hinted(offers, params, count, kind, options):
    records, _ = offers
    pool = FakePool()
    assert await operation_bus.submit(pool, 42, kind, params, total_items=count, **options) == 77
    assert records == []
    assert pool.committed


@pytest.mark.asyncio
async def test_duplicate_or_nested_uncommitted_operation_does_not_hint(offers):
    records, _ = offers
    reused, nested = FakePool(reused=22), FakePool(outer=True)
    assert await operation_bus.submit(reused, 42, OP, NORMAL, total_items=2) == 22
    assert reused.stored_params is None
    assert await operation_bus.submit(nested, 42, OP, NORMAL, total_items=2) == 77
    assert not nested.committed and nested.in_transaction
    assert records == []


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["commit_fails", "release_fails"])
async def test_uncertain_submit_does_not_hint(offers, failure):
    records, _ = offers
    with pytest.raises(RuntimeError, match="failed"):
        await operation_bus.submit(FakePool(**{failure: True}), 42, OP, NORMAL, total_items=2)
    assert not records


@pytest.mark.asyncio
async def test_hint_failure_does_not_fail_a_committed_submit(offers):
    _, hint = offers

    def broken_offer(*_args, **_kwargs):
        raise RuntimeError("listener unavailable")

    hint.offer = broken_offer
    pool = FakePool()
    assert await operation_bus.submit(pool, 42, OP, NORMAL, total_items=2) == 77
    assert pool.committed


@pytest.mark.asyncio
@pytest.mark.skipif(not DSN, reason="requires disposable PostgreSQL")
async def test_committed_submit_visible_and_savepoint_rollback_is_silent(offers):
    records, _ = offers
    async with asyncpg.create_pool(DSN, min_size=2, max_size=4) as pool:
        owner = 8817706201
        committed = await operation_bus.submit(pool, owner, OP, NORMAL, total_items=2)
        assert records == [(committed, pool)]
        assert await pool.fetchval("SELECT status FROM operation_queue WHERE id=$1", committed) == "pending"

        async with pool.acquire() as conn:
            class NestedPool:
                @asynccontextmanager
                async def acquire(self):
                    yield conn

            transaction = conn.transaction()
            await transaction.start()
            try:
                rolled_back = await operation_bus.submit(
                    NestedPool(), owner, OP, NORMAL, total_items=2, dedup_window_sec=0,
                )
                assert await conn.fetchval("SELECT id FROM operation_queue WHERE id=$1", rolled_back) == rolled_back
                assert await pool.fetchval("SELECT id FROM operation_queue WHERE id=$1", rolled_back) is None
                assert records == [(committed, pool)]
            finally:
                await transaction.rollback()
        assert await pool.fetchval("SELECT id FROM operation_queue WHERE id=$1", rolled_back) is None
        await pool.execute("DELETE FROM operation_queue WHERE id=$1", committed)


def test_unconfirmed_health_claim_ticket_is_always_a_triple():
    """Контракт T11: ticket — (op_id, owner_id, claimed_at), не пара.

    `_restore_unconfirmed_health_claim` делает `op_id, owner_id, claimed_at = ticket`.
    Обрыв на паре давал «not enough values to unpack (expected 3, got 2)».
    """
    import inspect
    from services import op_worker as w

    src = inspect.getsource(w._process_pending)
    # Единственный return «билета» — ровно три поля.
    assert 'return row["id"], row["owner_id"], row["dispatch_claimed_at"]' in src
    restore = inspect.getsource(w._restore_unconfirmed_health_claim)
    assert "op_id, owner_id, claimed_at = ticket" in restore
