"""Daily availability observations may only update the resource they observed."""
import os
import random
import uuid
from unittest.mock import AsyncMock
from urllib.parse import urlsplit

import asyncpg
import pytest

from services import op_worker, resource_farm_ops as ops


@pytest.fixture
def local_dsn():
    dsn = os.getenv("INFRAGRAM_TEST_DSN")
    if not dsn:
        pytest.skip("needs test PostgreSQL")
    assert urlsplit(dsn).hostname in {"127.0.0.1", "::1", "localhost"}, "requires a disposable loopback database"
    return dsn


class NoDelay(random.Random):
    def uniform(self, a, b):
        return 0


async def _insert(pool, owner, creator, tg_id, *, status="warming"):
    return await pool.fetchval(
        """INSERT INTO farm_resources
             (owner_id,creator_acc_id,tg_id,status,kind,title,last_error)
           VALUES($1,$2,$3,$4,'channel','test availability snapshot','prior') RETURNING id""",
        owner, creator, tg_id, status)


def _offline(monkeypatch, owner, callback):
    async def accounts(_pool, uid, ids, action):
        assert uid == owner and action == "post"
        if ids == []:  # Initial post selector when nothing is due.
            return []
        assert len(ids) == 1
        assert isinstance(ids[0], int) and ids[0] > 0
        return [{"id": ids[0]}]

    async def deny(*args, **kwargs):
        pytest.fail("unexpected external effect")

    monkeypatch.setattr(ops, "_accounts", accounts)
    monkeypatch.setattr(op_worker, "_is_cancelled", AsyncMock(return_value=False))
    monkeypatch.setattr(op_worker, "try_claim_account", AsyncMock(return_value=True))
    monkeypatch.setattr(op_worker, "release_accounts", AsyncMock())
    monkeypatch.setattr(ops.tg, "check_alive", callback)
    monkeypatch.setattr(ops.tg, "promote_bot", deny)
    monkeypatch.setattr(ops.tg, "promote_backup", deny)
    monkeypatch.setattr(ops.tg, "view_and_react", deny)


@pytest.mark.asyncio
@pytest.mark.parametrize("creator,tg_id", [(None, 7), (5, None), (0, 7), (5, 0)])
async def test_incomplete_resource_never_claims_or_aborts_report(monkeypatch, local_dsn, creator, tg_id):
    owner = 670000000000000 + uuid.uuid4().int % 10000000000000
    async with asyncpg.create_pool(local_dsn, min_size=1, max_size=3) as pool:
        rid = await _insert(pool, owner, creator, tg_id)
        try:
            probe = AsyncMock(side_effect=AssertionError("incomplete identity must not probe"))
            _offline(monkeypatch, owner, probe)
            result = await ops.exec_tend(pool, None, 11, owner, {})
            assert result["status"] == "done"
            assert result["checked"] == result["lost"] == 0
            assert result["selection"] == {"channel_group": 0, "bot": 0}
            op_worker.try_claim_account.assert_not_awaited()
            probe.assert_not_awaited()
            row = await pool.fetchrow("SELECT status, alive_checked_at,last_error FROM farm_resources WHERE id=$1", rid)
            assert tuple(row.values()) == ("warming", None, "prior")
        finally:
            await pool.execute("DELETE FROM farm_resources WHERE id=$1", rid)


@pytest.mark.asyncio
@pytest.mark.parametrize("changed,outcome", [
    (None, "ok"), (None, "not_found"), (None, "restricted"), ("owner", "not_found"), ("creator", "ok"),
    ("target", "not_found"), ("hash", "ok"), ("kind", "ok"),
    ("status", "ok"), ("observation", "not_found"), ("reserved", "not_found"),
])
async def test_apply_only_to_unchanged_resource(monkeypatch, local_dsn, changed, outcome):
    owner = 770000000000000 + uuid.uuid4().int % 10000000000000
    async with asyncpg.create_pool(local_dsn, min_size=1, max_size=3) as pool:
        rid = await _insert(pool, owner, 5, 7, status="reserved" if changed == "reserved" else "warming")
        mutations = {
            "owner": "owner_id=owner_id+1",
            "creator": "creator_acc_id=6",
            "target": "tg_id=8",
            "hash": "access_hash=42",
            "kind": "kind='group'",
            "status": "status='confirmed'",
            "observation": "alive_checked_at='2026-12-10 09:00:00+00'::timestamptz",
        }
        expected_at_write = None
        async def probe(account, target, access_hash):
            nonlocal expected_at_write
            assert (account["id"], target, access_hash) == (5, 7, 0)
            if changed in mutations:
                async with pool.acquire() as other:
                    async with other.transaction():
                        await other.execute("UPDATE farm_resources SET " + mutations[changed] + " WHERE id=$1", rid)
            expected_at_write = await pool.fetchrow("SELECT * FROM farm_resources WHERE id=$1", rid)
            return {"outcome": outcome, "restricted": outcome == "restricted"}

        try:
            _offline(monkeypatch, owner, AsyncMock(side_effect=probe))
            counters = {"checked": 0, "lost": 0}
            await ops._maintain(pool, owner, 11, counters, NoDelay())
            assert counters["checked"] == 1
            final = await pool.fetchrow("SELECT * FROM farm_resources WHERE id=$1", rid)
            if changed is None:
                assert final["alive_checked_at"] is not None
                assert final["status"] == ("warming" if outcome == "ok" else "failed")
                assert counters["lost"] == (0 if outcome == "ok" else 1)
            else:
                assert dict(final) == dict(expected_at_write)
                assert counters["lost"] == 0
            op_worker.release_accounts.assert_awaited_once_with([5])
        finally:
            await pool.execute("DELETE FROM farm_resources WHERE id=$1", rid)

@pytest.mark.asyncio
async def test_invalid_rows_do_not_consume_daily_read_only_batch(monkeypatch, local_dsn):
    owner = 870000000000000 + uuid.uuid4().int % 10000000000000
    async with asyncpg.create_pool(local_dsn, min_size=1, max_size=3) as pool:
        ids = []
        try:
            for idx in range(20):
                ids.append(await _insert(pool, owner, None, idx + 1))
            ids.append(await _insert(pool, owner, 5, -71))
            probe = AsyncMock(return_value={"outcome": "ok"})
            _offline(monkeypatch, owner, probe)
            result = await ops.exec_tend(pool, None, 11, owner, {})
            assert result["status"] == "done" and result["checked"] == 1 and result["lost"] == 0
            probe.assert_awaited_once_with({"id": 5}, -71, 0)
            assert await pool.fetchval("SELECT count(*) FROM farm_resources WHERE id=ANY($1) AND alive_checked_at IS NOT NULL", ids) == 1
        finally:
            await pool.execute("DELETE FROM farm_resources WHERE id=ANY($1::bigint[])", ids)
