"""Defensive retry admission checks on disposable local PostgreSQL only.

The pending operation rows are check_accounts_health fixtures. No worker,
health check or Telegram request is started. The transaction is rolled back.
"""
from __future__ import annotations

import asyncio
import json
import os
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

import asyncpg
import pytest

_DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(
    not _DSN or urlsplit(_DSN).hostname != "127.0.0.1",
    reason="requires disposable loopback PostgreSQL",
)
_OWNER = 99099321
_OTHER_OWNER = 99099322
_CONSTRAINT = "operation_queue_dead_letter_receipt_ready"
_BUSY_CONSTRAINT = "operation_queue_dead_letter_source_busy"

# Match the INSERT columns used by the previous release's operation bus.
_SUBMIT = """
    INSERT INTO operation_queue(
        owner_id, op_type, status, params, total_items, done_items, scheduled_for,
        template_id, max_retries, label, created_at
    ) VALUES($1, 'check_accounts_health', 'pending', $2::jsonb, 3, 0,
             NULL, NULL, 0, 'local fixture', now())
    RETURNING id
"""


@asynccontextmanager
async def _local_case():
    conn = await asyncpg.connect(_DSN)
    tx = conn.transaction()
    await tx.start()
    try:
        yield conn
    finally:
        await tx.rollback()
        await conn.close()


async def _source(conn, *, due=True):
    return await conn.fetchval(
        """
        INSERT INTO operation_queue(
            owner_id, op_type, params, status, total_items, done_items,
            retry_count, max_retries, label, started_at, finished_at,
            dead_letter_receipt_due_at
        ) VALUES($1, 'check_accounts_health', '{}'::jsonb, 'failed', 3, 2,
                 0, 0, 'stopped local fixture', now() - interval '1 hour', now(),
                 CASE WHEN $2 THEN now() + interval '5 minutes' END)
        RETURNING id
        """,
        _OWNER, due,
    )


async def _submit(conn, params=None, owner=_OWNER):
    return await conn.fetchval(_SUBMIT, owner, json.dumps(params or {}))


@pytest.mark.parametrize("reference", ["retry_of_op", "cloned_from_op"])
@pytest.mark.parametrize("as_text", [False, True])
def test_old_insert_cannot_admit_new_operation_while_receipt_is_due(reference, as_text):
    async def scenario():
        async with _local_case() as conn:
            source = await _source(conn)
            params = {reference: str(source) if as_text else source}
            with pytest.raises(asyncpg.CheckViolationError) as exc:
                # Use a savepoint to inspect state after the rejected INSERT.
                async with conn.transaction():
                    await _submit(conn, params)
            assert exc.value.sqlstate == "23514"
            assert exc.value.constraint_name == _CONSTRAINT
            assert await conn.fetchval(
                """SELECT count(*) FROM operation_queue
                   WHERE owner_id=$1 AND params->>$2=$3""",
                _OWNER, reference, str(source),
            ) == 0
            assert await conn.fetchval(
                """SELECT status='failed' AND result IS NULL
                   AND dead_letter_receipt_due_at IS NOT NULL
                   FROM operation_queue WHERE owner_id=$1 AND id=$2""",
                _OWNER, source,
            )

    asyncio.run(scenario())


@pytest.mark.parametrize("reference", ["retry_of_op", "cloned_from_op"])
def test_retry_fence_does_not_block_normal_submissions(reference):
    async def scenario():
        async with _local_case() as conn:
            pending = await _source(conn)
            ordinary = await _source(conn, due=False)
            finalized = await _source(conn)
            assert await conn.execute(
                """UPDATE operation_queue
                   SET dead_letter_receipt_due_at=NULL, result='{"ok":2}'::jsonb
                   WHERE id=$1 AND owner_id=$2""",
                finalized, _OWNER,
            ) == "UPDATE 1"
            for params, owner in (
                ({}, _OWNER),
                ({reference: ordinary}, _OWNER),
                ({reference: finalized}, _OWNER),
                ({reference: pending}, _OTHER_OWNER),
            ):
                inserted = await _submit(conn, params, owner)
                assert await conn.fetchval(
                    "SELECT status='pending' AND owner_id=$2 FROM operation_queue WHERE id=$1",
                    inserted, owner,
                )

    asyncio.run(scenario())


async def _legacy_children(conn, source):
    return await conn.fetchval(
        """SELECT count(*) FROM operation_queue WHERE owner_id=$1
           AND (params->>'retry_of_op'=$2 OR params->>'cloned_from_op'=$2)""",
        _OWNER, str(source),
    )


@pytest.mark.parametrize("two_sources", [False, True])
def test_old_insert_refuses_contended_source_then_committed_marker(two_sources):
    async def scenario():
        settle = await asyncpg.connect(_DSN)
        try:
            attempt = await asyncpg.connect(_DSN)
            try:
                other = await _source(settle, due=False) if two_sources else None
                source = await _source(settle, due=False)
                params = {"retry_of_op": source}
                if other is not None:
                    params["cloned_from_op"] = other
                try:
                    async with settle.transaction():
                        # Confirm an uncommitted row update is holding the exact
                        # source. Plain read by the other connection still sees
                        # the previous MVCC version.
                        updated = await settle.execute(
                            """UPDATE operation_queue SET dead_letter_receipt_due_at=now()
                               WHERE id=$1 AND owner_id=$2""",
                            source, _OWNER,
                        )
                        assert updated == "UPDATE 1"
                        assert not await attempt.fetchval(
                            """SELECT dead_letter_receipt_due_at IS NOT NULL
                               FROM operation_queue WHERE id=$1 AND owner_id=$2""",
                            source, _OWNER,
                        )
                        with pytest.raises(asyncpg.LockNotAvailableError) as busy:
                            # Intentionally leave connection lock_timeout at
                            # its default. The database guard must refuse while
                            # the writer remains blocked from committing here.
                            await asyncio.wait_for(_submit(attempt, params), timeout=1)
                        assert (busy.value.sqlstate, busy.value.constraint_name) == (
                            "55P03", _BUSY_CONSTRAINT,
                        )
                        assert await _legacy_children(attempt, source) == 0
                    with pytest.raises(asyncpg.CheckViolationError) as pending:
                        await _submit(attempt, params)
                    assert (pending.value.sqlstate, pending.value.constraint_name) == (
                        "23514", _CONSTRAINT,
                    )
                    assert await _legacy_children(attempt, source) == 0
                    if other is not None:
                        assert await _legacy_children(attempt, other) == 0
                finally:
                    await settle.execute(
                        "DELETE FROM operation_queue WHERE owner_id=$1 AND id=ANY($2::int[])",
                        _OWNER, [source] if other is None else [source, other],
                    )
            finally:
                await attempt.close()
        finally:
            await settle.close()

    asyncio.run(scenario())


def test_migration_replay_keeps_one_equivalent_guard():
    async def scenario():
        async with _local_case() as conn:
            sql = (
                Path(__file__).resolve().parents[1] / "schema_v426_dead_letter_receipt.sql"
            ).read_text(encoding="utf-8")
            await conn.execute(sql)
            await conn.execute(sql)
            assert await conn.fetchval(
                """SELECT count(*) FROM pg_trigger
                    WHERE tgrelid='operation_queue'::regclass
                      AND tgname='trg_guard_operation_dead_letter_receipt'
                      AND NOT tgisinternal"""
            ) == 1
            source = await _source(conn)
            with pytest.raises(asyncpg.CheckViolationError) as exc:
                async with conn.transaction():
                    await _submit(conn, {"retry_of_op": source})
            assert exc.value.constraint_name == _CONSTRAINT

    asyncio.run(scenario())
