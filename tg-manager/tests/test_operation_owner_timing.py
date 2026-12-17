"""Synthetic receipt-window tests for the exact-owner SELECT; no runtime rollout."""
import asyncio
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
import json
import os
from unittest.mock import AsyncMock

import asyncpg
import pytest

from services.operation_owner_timing import read_owner_timing

START = datetime(2026, 1, 3, tzinfo=UTC)
END = START + timedelta(days=1)
AS_OF = END + timedelta(days=1)


def _read(db, *, actor=71, owner=71, start=START, end=END, **opts):
    return read_owner_timing(
        db, owner_id=owner, authenticated_actor_id=actor,
        window_start=start, window_end=end, as_of=AS_OF, **opts,
    )


def test_denied_or_invalid_window_never_reads_database():
    db = AsyncMock()

    async def go():
        assert await _read(db, actor=72) is None
        assert await _read(db, actor=True, owner=1) is None
        for changes in (dict(start=START - timedelta(days=40)), dict(end=START),
                        dict(end=AS_OF + timedelta(seconds=1)), dict(limit=True),
                        dict(start=START.replace(tzinfo=None))):
            with pytest.raises(ValueError):
                await _read(db, **changes)
        db.fetch.assert_not_awaited()

    asyncio.run(go())


def test_failed_read_is_not_an_empty_inventory():
    db = AsyncMock()
    db.fetch.side_effect = OSError("fixture unavailable")
    with pytest.raises(OSError):
        asyncio.run(_read(db))


@pytest.mark.skipif(not os.getenv("OP_OWNER_TIMING_TEST_DSN"), reason="disposable PostgreSQL required")
def test_real_owner_scope_queue_exclusions_bounded_windows_and_no_ids_returned():
    async def go():
        conn = await asyncpg.connect(os.environ["OP_OWNER_TIMING_TEST_DSN"])
        try:
            await conn.execute("""
                CREATE TEMP TABLE operation_queue (
                    id bigint PRIMARY KEY, owner_id bigint NOT NULL, op_type text NOT NULL,
                    status text NOT NULL, created_at timestamptz NOT NULL, scheduled_for timestamptz,
                    started_at timestamptz, finished_at timestamptz, cancel_receipt_confirmed_at timestamptz,
                    total_items integer,
                    retry_count integer DEFAULT 0, revive_count integer NOT NULL DEFAULT 0,
                    revive_total integer NOT NULL DEFAULT 0, revive_mark integer NOT NULL DEFAULT 0,
                    requires_approval boolean DEFAULT false, approved_at timestamptz,
                    pause_requested boolean NOT NULL DEFAULT false,
                    params jsonb DEFAULT '{"private":"fixture-content-never-read"}'::jsonb
                );
                CREATE INDEX ON operation_queue(owner_id, created_at DESC);
            """)
            await conn.executemany("""
                INSERT INTO operation_queue(id, owner_id, op_type, status, created_at, started_at,
                    finished_at,total_items)
                VALUES($1,$2,$3,'done',$4,$4::timestamptz+make_interval(secs=>$5),$4::timestamptz+interval '10 minutes',$6)
            """, [
                *[(i, 71, "deploy_network", START + timedelta(minutes=i), i * 10, i)
                  for i in range(1, 6)],
                *[(i + 5, 71, "mass_publish", START + timedelta(minutes=i), i, 110)
                  for i in range(1, 6)],
                (10011, 72, "contacts_sync", START + timedelta(minutes=10), 400, 17),
                (10012, 71, "contacts_sync", END, 30, 20),  # In adjacent next window only.
                (10013, 71, "contacts_sync", START - timedelta(seconds=1), 30, 1),
                (10014, 71, "raw-type-never-returned", START, 2, 0),
            ])
            # These operation receipts have valid timestamps, but do not prove
            # entry into an unscheduled local queue: none may bias that ranking.
            await conn.executemany("""
                INSERT INTO operation_queue(id,owner_id,op_type,status,created_at,scheduled_for,
                    started_at,finished_at,total_items,retry_count,requires_approval,revive_total)
                VALUES($1,71,'deploy_network',$2,$3,$4,$3::timestamptz+interval '1 hour',
                       $3::timestamptz+interval '2 hours',$5,$6,$7,$8)
            """, [
                (10001, "done", START, START + timedelta(minutes=45), 30, 0, False, 0),
                (10002, "done", START, None, 80, 1, False, 0),
                (10003, "done", START, None, 1, None, False, 0),
                (10004, "done", START, None, 2, 0, True, 0),
                (10005, "done", START, None, 3, 0, False, 1),
                (10006, "paused", START, None, None, 0, False, 0),
                (10007, "done", START, None, 1, 0, None, 0),
            ])
            async with conn.transaction(readonly=True):
                result = await _read(conn)
                by_type = {item.op_type: item for item in result.queue_by_type}
                assert result.inventory.inspected_rows == 18
                assert result.inventory.unregistered_or_invalid_rows == 1
                assert result.queue_ranked_types == ("deploy_network", "mass_publish")
                assert by_type["contacts_sync"].sample_count == 0  # No data from another owner/window.
                deploy = by_type["deploy_network"]
                assert deploy.sample_count == 12
                assert deploy.excluded == {
                    "approval": 1, "approval_metadata_ambiguous": 1, "paused": 1,
                    "retry_metadata_ambiguous": 1, "retry_or_revive": 2, "scheduled": 1,
                }
                assert deploy.unscheduled_claim_proxy.observed == 5
                assert deploy.unscheduled_claim_proxy.p95_ms == 50000
                assert deploy.size_buckets["21_to_100"] == 2
                assert deploy.size_buckets["unknown"] == 1
                assert result.preceding_window_end == START
                assert not result.window_truncated
                assert (await _read(conn, actor=72, owner=72)).inventory.inspected_rows == 1

                tiny = await _read(conn, limit=1)
                assert tiny.window_truncated and tiny.inventory.sampled_prefix_truncated
                sampled_type = tiny.queue_ranked_types
                assert not sampled_type
                # Latest two of this owner's records tie in time; highest
                # DB row ID wins deterministically without giving it to the client.
                td = {item.op_type: item for item in tiny.queue_by_type}
                assert td["mass_publish"].sample_count == 1 and td["deploy_network"].sample_count == 0
                prior = await _read(conn, start=START - timedelta(days=1), end=result.preceding_window_end)
                assert prior.inventory.inspected_rows == 1
                next_window = await _read(conn, start=END, end=AS_OF)
                assert next_window.inventory.inspected_rows == 1
                payload = json.dumps(asdict(result), default=str)
                assert not any(key in payload for key in (
                    '"owner_id"', '"id"', "fixture-content", "raw-type-never-returned",
                ))

            await conn.execute("""
                INSERT INTO operation_queue(id,owner_id,op_type,status,created_at,
                    started_at,finished_at,total_items)
                VALUES(10015,71,'deploy_network','done',$1,
                       $1::timestamptz + interval '8 minutes',
                       $1::timestamptz + interval '7 minutes',17)
            """, START)
            async with conn.transaction(readonly=True):
                result = await _read(conn)
                deploy = next(item for item in result.queue_by_type if item.op_type == "deploy_network")
                assert deploy.sample_count == 13
                assert deploy.unscheduled_claim_proxy.observed == 5
                assert deploy.unscheduled_claim_proxy.reasons == {"timestamps_reversed": 1}
                assert deploy.unscheduled_claim_proxy.p95_ms == 50_000
                family = next(item for item in result.inventory.operation_types
                              if item.op_type == "deploy_network")
                assert family.phases["enqueue_to_terminal"].observed == 12
                assert family.phases["claim_to_terminal"].reasons["timestamps_reversed"] == 1

            # Manual retry creates a fresh receipt with zero counters but explicit
            # lineage. It still contributes to launch-to-terminal, not to first-claim ranking.
            await conn.execute("""
                INSERT INTO operation_queue(id,owner_id,op_type,status,created_at,
                    started_at,finished_at,total_items,params)
                VALUES(10016,71,'deploy_network','done',$1,
                       $1::timestamptz + interval '30 minutes',
                       $1::timestamptz + interval '31 minutes',17,
                       '{"retry_of_op":20016,"private":"fixture-content-never-read"}'::jsonb)
            """, START)
            async with conn.transaction(readonly=True):
                result = await _read(conn)
                deploy = next(item for item in result.queue_by_type if item.op_type == "deploy_network")
                assert deploy.unscheduled_claim_proxy.observed == 5
                assert deploy.excluded["retry_or_revive"] == 3
                assert deploy.unscheduled_claim_proxy.p95_ms == 50_000
                family = next(item for item in result.inventory.operation_types
                              if item.op_type == "deploy_network")
                assert family.phases["enqueue_to_terminal"].observed == 13
                assert "20016" not in json.dumps(asdict(result), default=str)

        finally:
            await conn.close()

    asyncio.run(go())


@pytest.mark.skipif(not os.getenv("OP_OWNER_TIMING_TEST_DSN"), reason="disposable PostgreSQL required")
@pytest.mark.parametrize("via_pool", [False, True])
def test_pre_receipt_schema_preserves_owner_timing_in_existing_transaction(via_pool):
    """Legacy schema yields unknown cancellation receipt rather than aborting the reader."""
    from urllib.parse import urlsplit

    dsn = os.environ["OP_OWNER_TIMING_TEST_DSN"]
    assert urlsplit(dsn).hostname in {"127.0.0.1", "localhost", "::1"}

    async def go():
        pool = await asyncpg.create_pool(dsn, min_size=1, max_size=1) if via_pool else None
        conn = await pool.acquire() if pool else await asyncpg.connect(dsn)
        try:
            await conn.execute("""
                CREATE TEMP TABLE operation_queue (
                    id bigint PRIMARY KEY, owner_id bigint, op_type text,
                    status text, created_at timestamptz, scheduled_for timestamptz,
                    started_at timestamptz, finished_at timestamptz, total_items integer,
                    retry_count integer DEFAULT 0, revive_count integer DEFAULT 0,
                    revive_total integer DEFAULT 0, revive_mark integer DEFAULT 0,
                    requires_approval boolean DEFAULT false, approved_at timestamptz,
                    pause_requested boolean DEFAULT false, params jsonb DEFAULT '{}'::jsonb
                );
            """)
            await conn.execute("""
                INSERT INTO operation_queue(id,owner_id,op_type,status,created_at,started_at,finished_at,total_items)
                VALUES (7101,71,'contacts_sync','cancelled',$1,$1,$1,1),
                       (7201,72,'contacts_sync','cancelled',$1,$1,$1,1)
            """, START)
            async with conn.transaction(readonly=True):
                report = await _read(conn)
                assert report.inventory.inspected_rows == 1
                observed = next(x for x in report.inventory.operation_types if x.op_type == "contacts_sync")
                assert observed.phases["enqueue_to_cancel_receipt"].observed == 0
                assert observed.phases["enqueue_to_cancel_receipt"].unobserved == 1
                assert await _read(conn, owner=72, actor=71) is None
                assert await conn.fetchval("SELECT 1") == 1
            await conn.execute("ALTER TABLE operation_queue DROP COLUMN total_items")
            async with conn.transaction(readonly=True):
                with pytest.raises(asyncpg.UndefinedColumnError):
                    await _read(conn)
                assert await conn.fetchval("SELECT 1") == 1
        finally:
            if pool:
                await pool.release(conn)
                await pool.close()
            else:
                await conn.close()

    asyncio.run(go())
