"""Disposable DB only: prove visibility of the queue receipt before any handoff."""

import json
import os
from contextlib import asynccontextmanager

import asyncpg
import pytest


DSN = os.getenv("INFRAGRAM_TEST_DSN")
pytestmark = [pytest.mark.asyncio, pytest.mark.skipif(not DSN, reason="requires PostgreSQL")]
OWNER, BOT, WORKER = 816_530_001, 816_530_002, "atomic-receipt-fixture"
BODY = "synthetic fixture"
PARAMS = {"bot_id": BOT, "text": BODY, "segment": "active_7d", "user_ids": [8011]}


class Observed:
    def __init__(self, target, observer, snapshots, *, fault=None):
        self.target = target
        self.observer = observer
        self.snapshots = snapshots
        self.fault = fault

    def __getattr__(self, key):
        return getattr(self.target, key)

    @asynccontextmanager
    async def acquire(self, **kwargs):
        async with self.target.acquire(**kwargs) as conn:
            yield Observed(conn, self.observer, self.snapshots, fault=self.fault)

    @asynccontextmanager
    async def transaction(self):
        async with self.target.transaction():
            yield
        if self.fault == "commit-reply":
            raise RuntimeError("synthetic commit response lost")

    async def _query(self, method, sql, args):
        if self.fault == "link-rejected" and "UPDATE operation_queue" in sql and "SET params" in sql:
            # Simulate link write rejection, after child insert, before COMMIT.
            raise RuntimeError("synthetic receipt write rejected")
        ret = await getattr(self.target, method)(sql, *args)
        if "INSERT INTO broadcasts" in sql:
            rows = await self.observer.fetch(
                "SELECT id, status FROM broadcasts WHERE bot_id=$1 AND created_by=$2", BOT, OWNER)
            self.snapshots.append([dict(row) for row in rows])
        return ret

    async def fetchval(self, sql, *args):
        return await self._query("fetchval", sql, args)

    async def execute(self, sql, *args):
        return await self._query("execute", sql, args)


@pytest.mark.parametrize("fault", [None, "link-rejected", "commit-reply"])
async def test_worker_never_exposes_a_child_before_the_receipt(monkeypatch, fault):
    from database import db
    from services import broadcaster, op_worker

    pool = await asyncpg.create_pool(DSN, min_size=1, max_size=3)
    observer = await asyncpg.connect(DSN)
    calls, snapshots = [], []
    p = Observed(pool, observer, snapshots, fault=fault)
    op_id = None
    attempt_token = None
    try:
        await pool.execute(
            "INSERT INTO managed_bots(token, bot_id, username, is_active, added_by) "
            "VALUES($1,$2,'atomic_broadcast_fixture',TRUE,$3)", f"{BOT}:synthetic", BOT, OWNER)
        claim = await pool.fetchrow(
            """INSERT INTO operation_queue(owner_id, op_type, status, params, label, total_items,
                       started_at, claimed_by)
               VALUES($1,'run_broadcast','running',$2::jsonb,'atomic receipt test',1,NOW(),$3)
               RETURNING id, started_at""", OWNER, json.dumps(PARAMS), WORKER)
        op_id = claim["id"]
        attempt_token = op_worker._current_dispatch_attempt.set((op_id, OWNER, WORKER, claim["started_at"]))

        async def finish(*_args, **_kwargs):
            row = await observer.fetchrow(
                "SELECT params->>'broadcast_id' AS child FROM operation_queue WHERE id=$1", op_id)
            assert row["child"] == str(calls[0])  # handoff requires committed reference
            return {"status": "done"}

        monkeypatch.setattr(broadcaster, "start", lambda *a, **k: calls.append(a[2]))
        monkeypatch.setattr(broadcaster, "is_running", lambda _: False)
        monkeypatch.setattr(op_worker, "_await_broadcast", finish)
        try:
            result = await op_worker._exec_run_broadcast(p, None, op_id, OWNER, dict(PARAMS))
        except RuntimeError:
            if fault is None:
                raise
            result = {"status": "failed"}
        assert snapshots == [[]], "child was visible from a second session before the link"
        rows = await pool.fetch("SELECT id,target_user_ids::text AS targets FROM broadcasts WHERE bot_id=$1", BOT)
        saved = await pool.fetchval("SELECT params->>'broadcast_id' FROM operation_queue WHERE id=$1", op_id)
        if fault == "link-rejected":
            assert not rows and saved is None and not calls and result["status"] == "failed"
        else:
            assert len(rows) == 1 and saved == str(rows[0]["id"]) and rows[0]["targets"] == "[8011]"
            if fault == "commit-reply":
                assert not calls and result["status"] == "failed"
                # The queue can read the durable link next time, but startup
                # recovery is not entitled to admit a still-pending child.
                assert not any(r["id"] == rows[0]["id"] for r in await db.get_interrupted_broadcasts(pool))
            else:
                assert calls == [rows[0]["id"]] and result["status"] == "done"
    finally:
        if attempt_token is not None:
            op_worker._current_dispatch_attempt.reset(attempt_token)
        if op_id is not None:
            await pool.execute("DELETE FROM operation_queue WHERE id=$1", op_id)
        await pool.execute("DELETE FROM managed_bots WHERE bot_id=$1 AND added_by=$2", BOT, OWNER)
        await observer.close()
        await pool.close()


@pytest.mark.parametrize("state", [
    "missing-claim", "foreign-claim", "old-worker", "old-time", "cancelled",
    "paused", "approval", "future", "wrong-bot", "revoked", "token-rotated", "concurrent",
])
async def test_durable_admission_is_exact_and_creates_at_most_one_child(state):
    from datetime import timedelta
    import asyncio

    from services import op_worker

    pool = await asyncpg.create_pool(DSN, min_size=1, max_size=3)
    try:
        token = f"{BOT}:synthetic"
        await pool.execute(
            "INSERT INTO managed_bots(token,bot_id,username,is_active,added_by) "
            "VALUES($1,$2,'atomic_broadcast_fixture',$3,$4)",
            token, BOT, state!="revoked", OWNER)
        params = {**PARAMS, "bot_id": BOT+1 if state=="wrong-bot" else BOT}
        op = await pool.fetchrow(
            """INSERT INTO operation_queue (owner_id,op_type,status,params,label,total_items,
                       started_at,claimed_by,pause_requested,requires_approval,scheduled_for)
               VALUES($1,'run_broadcast',$2,$3::jsonb,'atomic claim fixture',1,NOW(),$4,$5,$6,
                      CASE WHEN $7 THEN NOW()+interval '3 hours' ELSE NULL END)
               RETURNING id,started_at""",
            OWNER,"cancelled" if state=="cancelled" else "running",json.dumps(params),
            WORKER,state=="paused",state=="approval",state=="future")
        attempt = (
            op["id"], OWNER+int(state=="foreign-claim"),
            "replaced-worker" if state=="old-worker" else WORKER,
            op["started_at"]-timedelta(seconds=int(state=="old-time")),
        ) if state!="missing-claim" else None
        ctx = op_worker._current_dispatch_attempt.set(attempt)
        try:
            async def bind():
                return await op_worker._create_single_broadcast_receipt(
                    pool,op["id"],OWNER,BOT,token if state!="token-rotated" else "old",
                    BODY,1,[8011],None,False)

            if state=="concurrent":
                values = await asyncio.gather(bind(), bind())
                assert values.count(None)==1
                only = next(value for value in values if value is not None)
                assert await pool.fetchval(
                    "SELECT params->>'broadcast_id' FROM operation_queue WHERE id=$1", op["id"]
                ) == str(only)
            else:
                assert await bind() is None
        finally:
            op_worker._current_dispatch_attempt.reset(ctx)
        assert await pool.fetchval(
            "SELECT count(*) FROM broadcasts WHERE bot_id=$1", BOT
        ) == int(state=="concurrent")
    finally:
        await pool.execute("DELETE FROM operation_queue WHERE owner_id=$1 AND label='atomic claim fixture'", OWNER)
        await pool.execute("DELETE FROM managed_bots WHERE bot_id=$1 AND added_by=$2", BOT, OWNER)
        await pool.close()
