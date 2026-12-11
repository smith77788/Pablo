"""The write clock distinguishes the cancelled receipt from stop request time."""

import json
import os
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

import asyncpg
import pytest

from tests.isolated_migrated_pg import migrated_local_dsn  # noqa: F401 (pytest fixture)


NAME = "schema_v423_cancel_receipt_confirmed_at.sql"
DDL = (Path(__file__).resolve().parents[1] / NAME).read_text()
CANCELLED = {"status": "cancelled", "ok": 0, "failed": 0, "total": 0, "summary": "Отменена"}
STOPPED = datetime(2024, 4, 2, tzinfo=UTC)


@pytest.fixture
def local_connect():
    dsn = os.getenv("INFRAGRAM_TEST_DSN")
    if not dsn:
        pytest.skip("requires migrated disposable PostgreSQL")
    assert urlsplit(dsn).hostname in {"127.0.0.1", "::1", "localhost"}
    return lambda: asyncpg.connect(dsn)


async def _snapshot(conn, oid):
    return await conn.fetchrow(
        """SELECT finished_at,cancel_receipt_confirmed_at FROM operation_queue WHERE id=$1""", oid)


@pytest.mark.asyncio
async def test_migrated_queue_stamps_only_the_actual_cancelled_result(migrated_local_dsn):
    conn = await asyncpg.connect(migrated_local_dsn)
    outer = conn.transaction()
    await outer.start()
    try:
        assert await conn.fetchval("SELECT status FROM schema_migrations WHERE filename=$1", NAME) == "ok"
        oid = await conn.fetchval("""
            INSERT INTO operation_queue(owner_id,op_type,status,params,created_at)
            VALUES(9717888,'check_accounts_health','running','{}',TIMESTAMPTZ '2024-04-01')
            RETURNING id
        """)
        await conn.execute("UPDATE operation_queue SET status='cancelled', finished_at=$2 WHERE id=$1", oid, STOPPED)
        assert dict(await _snapshot(conn, oid)) == {"finished_at": STOPPED, "cancel_receipt_confirmed_at": None}
        samples = [
            None, "null", "[]", "{}", json.dumps({"status": "cancelled"}),
            json.dumps({**CANCELLED, "status": "done"}),
            json.dumps({**CANCELLED, "ok": -1}),
            json.dumps({**CANCELLED, "failed": 0.5}),
            json.dumps({**CANCELLED, "total": "0"}),
            json.dumps({**CANCELLED, "summary": " \t\n "}),
        ]
        for malformed in samples:
            await conn.execute("UPDATE operation_queue SET result=$2::jsonb WHERE id=$1", oid, malformed)
            assert (await _snapshot(conn, oid))["cancel_receipt_confirmed_at"] is None
        before = await conn.fetchval("SELECT clock_timestamp()")
        await conn.execute("UPDATE operation_queue SET result=$2::jsonb WHERE id=$1", oid, json.dumps(CANCELLED))
        after = await conn.fetchval("SELECT clock_timestamp()")
        snap = await _snapshot(conn, oid)
        stamp = snap["cancel_receipt_confirmed_at"]
        assert snap["finished_at"] == STOPPED < before <= stamp <= after
        await conn.execute("""
            UPDATE operation_queue SET result=$2::jsonb,
                cancel_receipt_confirmed_at=clock_timestamp() WHERE id=$1
        """, oid, json.dumps({**CANCELLED, "summary": "Итог уже подтверждён"}))
        assert (await _snapshot(conn, oid))["cancel_receipt_confirmed_at"] == stamp
        # A result reset can roll back, including the trigger-maintained clock.
        rollback = conn.transaction()
        await rollback.start()
        await conn.execute("UPDATE operation_queue SET result=NULL WHERE id=$1", oid)
        assert (await _snapshot(conn, oid))["cancel_receipt_confirmed_at"] is None
        await rollback.rollback()
        assert (await _snapshot(conn, oid))["cancel_receipt_confirmed_at"] == stamp
        # Even a correction that still sorts before the receipt changes the
        # request marker paired with this timestamp; it isn't a measured span.
        await conn.execute("UPDATE operation_queue SET finished_at=finished_at+interval '1 second' WHERE id=$1", oid)
        corrected = await _snapshot(conn, oid)
        assert STOPPED < corrected["finished_at"] < stamp
        assert corrected["cancel_receipt_confirmed_at"] is None
        await conn.execute("UPDATE operation_queue SET result=result WHERE id=$1", oid)
        assert (await _snapshot(conn, oid))["cancel_receipt_confirmed_at"] is None
    finally:
        await outer.rollback()
        await conn.close()


@pytest.mark.asyncio
async def test_additive_upgrade_never_backfills_historical_receipt_and_accepts_old_writer(local_connect):
    conn = await local_connect()
    outer = conn.transaction()
    await outer.start()
    try:
        await conn.execute("""
            CREATE SCHEMA fixture_cancel_clock;
            SET LOCAL search_path=fixture_cancel_clock,public;
            CREATE TABLE operation_queue (
                id INTEGER PRIMARY KEY, status TEXT, result JSONB, finished_at TIMESTAMPTZ, info TEXT
            );
        """)
        await conn.executemany("""INSERT INTO operation_queue(id,status,result,finished_at)
            VALUES ($1,$2,$3::jsonb,$4)""", [
            (1, "cancelled", json.dumps(CANCELLED), STOPPED),
            (2, "running", json.dumps(CANCELLED), None),
            (3, "cancelled", None, STOPPED),
        ])
        await conn.execute(DDL)
        assert await conn.fetchval(
            "SELECT count(*) FROM operation_queue WHERE cancel_receipt_confirmed_at IS NOT NULL"
        ) == 0
        await conn.execute("UPDATE operation_queue SET info='immutable history' WHERE id=1")
        await conn.execute("UPDATE operation_queue SET result=result || '{\"extra\": true}'::jsonb WHERE id=1")
        assert (await _snapshot(conn, 1))["cancel_receipt_confirmed_at"] is None
        await conn.execute("UPDATE operation_queue SET status='cancelled',finished_at=$1 WHERE id=2", STOPPED)
        assert (await _snapshot(conn, 2))["cancel_receipt_confirmed_at"] is None
        # No explicit timestamp in either the old split UPDATE or the old
        # single INSERT that simultaneously provides state and evidence.
        await conn.execute("UPDATE operation_queue SET result=$1::jsonb WHERE id=3", json.dumps(CANCELLED))
        await conn.execute("INSERT INTO operation_queue(id,status,result,finished_at) VALUES (4,'cancelled',$1::jsonb,$2)",
                           json.dumps(CANCELLED), STOPPED)
        for oid in (3, 4):
            assert (await _snapshot(conn, oid))["cancel_receipt_confirmed_at"] > STOPPED
        stamp = (await _snapshot(conn, 3))["cancel_receipt_confirmed_at"]
        await conn.execute(DDL)
        assert (await _snapshot(conn, 3))["cancel_receipt_confirmed_at"] == stamp
        await conn.execute("UPDATE operation_queue SET status='running' WHERE id=3")
        assert (await _snapshot(conn, 3))["cancel_receipt_confirmed_at"] is None
        await conn.execute("""
            UPDATE operation_queue SET status='cancelled',result=$1::jsonb,finished_at=$2 WHERE id=3
        """, json.dumps({**CANCELLED, "summary": "Новая отмена"}), STOPPED)
        assert (await _snapshot(conn, 3))["cancel_receipt_confirmed_at"] >= stamp
    finally:
        await outer.rollback()
        await conn.close()
