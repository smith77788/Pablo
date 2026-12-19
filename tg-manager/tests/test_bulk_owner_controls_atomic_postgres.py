"""An owner control commits both queue changes or acknowledges neither."""
from __future__ import annotations

import json
import os
from urllib.parse import urlsplit

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(not DSN, reason="INFRAGRAM_TEST_DSN required")


async def _request(pool, action, authenticated, monkeypatch):
    from services import mini_app_api

    monkeypatch.setattr(mini_app_api, "_get_uid", lambda _: 1 if authenticated else None)
    app = web.Application()
    mini_app_api.setup_routes(app, pool)
    path = f"/api/miniapp/operations/{action}"
    route = next(r for r in app.router.routes()
                 if r.method == "POST" and r.resource.canonical == path)
    return await route.handler(make_mocked_request("POST", path, app=app))


@pytest.mark.asyncio
@pytest.mark.parametrize("surface", ["miniapp", "bot"])
@pytest.mark.parametrize("action", ["pause", "resume"])
async def test_rejected_intent_does_not_commit_half_the_bulk_transition(surface, action, monkeypatch):
    import asyncpg
    from services import op_owner_controls

    target = urlsplit(DSN)
    assert target.hostname in {"127.0.0.1", "::1", "localhost"} and target.port, (
        "Bulk rollback tests require an explicit loopback PostgreSQL DSN")
    pausing = action == "pause"
    starting = "pending" if pausing else "paused"
    ending = "paused" if pausing else "pending"
    async with asyncpg.create_pool(DSN, min_size=1, max_size=1) as pool:
        # The only physical connection owns this temp table; no shared CI rows.
        await pool.execute("""
            CREATE TEMP TABLE operation_queue (
                id bigint PRIMARY KEY, owner_id bigint NOT NULL, status text NOT NULL,
                pause_requested boolean NOT NULL, acct_wait_since timestamptz,
                scheduled_for timestamptz, done_items integer, result jsonb
            );
            CREATE FUNCTION pg_temp.reject_running_intent() RETURNS trigger
            LANGUAGE plpgsql AS $$
            BEGIN
                IF OLD.id = 2 AND OLD.pause_requested IS DISTINCT FROM NEW.pause_requested THEN
                    RAISE EXCEPTION 'synthetic intent write rejection';
                END IF;
                RETURN NEW;
            END $$;
            CREATE TRIGGER reject_intent BEFORE UPDATE ON operation_queue
            FOR EACH ROW EXECUTE FUNCTION pg_temp.reject_running_intent();
        """)
        await pool.execute("""
            INSERT INTO operation_queue VALUES
            (1, 1, $1, $2, now(), now() + interval '1 hour', 4, '{"saved":true}'),
            (2, 1, 'running', $2, now(), NULL, 6, '{"saved":true}'),
            (3, 2, $1, $2, now(), NULL, 2, '{"saved":true}');
        """, starting, not pausing)

        async def snapshot():
            return await pool.fetch("SELECT * FROM operation_queue ORDER BY id")

        before = await snapshot()
        if surface == "miniapp":
            assert (await _request(pool, action, False, monkeypatch)).status == 401
            assert await snapshot() == before
            reply = await _request(pool, action, True, monkeypatch)
            assert (reply.status, await snapshot()) == (500, before)
        else:
            invoke = op_owner_controls.pause_all if pausing else op_owner_controls.resume_all
            with pytest.raises(asyncpg.RaiseError, match="synthetic intent write rejection"):
                await invoke(pool, 1)
            assert await snapshot() == before

        await pool.execute("DROP TRIGGER reject_intent ON operation_queue")
        if surface == "miniapp":
            reply = await _request(pool, action, True, monkeypatch)
            payload = json.loads(reply.body)
            assert reply.status == 200 and payload["ok"] is True
            assert payload["paused" if pausing else "resumed"] == 1
            assert payload["pause_requested" if pausing else "unmarked"] == (2 if pausing else 1)
        else:
            ok, _ = await invoke(pool, 1)
            assert ok
        queued, running, stranger = await snapshot()
        assert (queued["status"], queued["acct_wait_since"]) == (ending, None)
        assert (running["status"], running["pause_requested"]) == ("running", pausing)
        assert stranger == before[2]
        for current, old in zip((queued, running), before):
            for field in ("scheduled_for", "done_items", "result"):
                assert current[field] == old[field]


@pytest.mark.asyncio
@pytest.mark.parametrize("owned_running", [False, True])
async def test_bot_bulk_receipt_distinguishes_running_and_nonrunning_flags(owned_running):
    import asyncpg
    from services import op_owner_controls

    target = urlsplit(DSN)
    assert target.hostname in {"127.0.0.1", "::1", "localhost"} and target.port
    async with asyncpg.create_pool(DSN, min_size=1, max_size=1) as pool:
        await pool.execute("""
            CREATE TEMP TABLE operation_queue (
                id bigint PRIMARY KEY, owner_id bigint NOT NULL, status text NOT NULL,
                pause_requested boolean NOT NULL DEFAULT FALSE, acct_wait_since timestamptz,
                scheduled_for timestamptz, done_items integer NOT NULL DEFAULT 6
            );
            INSERT INTO operation_queue(id,owner_id,status,scheduled_for)
                VALUES (1,1,'pending',now() + interval '1 hour'),(2,1,'paused',NULL),
                       (3,1,'scheduled',now() + interval '1 hour'),(4,1,'waiting_approval',NULL),
                       (5,2,'running',NULL);
        """)
        if owned_running:
            await pool.execute("INSERT INTO operation_queue(id,owner_id,status) VALUES (6,1,'running')")
        before = await pool.fetch("SELECT id,scheduled_for,done_items FROM operation_queue ORDER BY id")
        paused, pause_message = await op_owner_controls.pause_all(pool, 1)
        resumed, resume_message = await op_owner_controls.resume_all(pool, 1)
        assert paused and resumed
        assert "приостановлено в очереди: 1" in pause_message
        assert "возвращено в очередь: 2" in resume_message
        assert "других операций: 4" in pause_message
        assert "других операций: 2" in resume_message
        for msg in (pause_message, resume_message):
            assert ("выполняющихся: 1" in msg) is owned_running
            assert "остановятся" not in msg and "продолжат" not in msg
        expected = [("pending", False), ("pending", False), ("scheduled", False),
                    ("waiting_approval", False), ("running", False)]
        if owned_running:
            expected.append(("running", False))
        rows = await pool.fetch("SELECT status,pause_requested FROM operation_queue ORDER BY id")
        assert [tuple(row) for row in rows] == expected
        assert await pool.fetch("SELECT id,scheduled_for,done_items FROM operation_queue ORDER BY id") == before
        assert (await op_owner_controls.resume_all(pool, 1))[0] is False
        assert (await op_owner_controls.pause_all(pool, 99))[0] is False
