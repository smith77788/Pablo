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
            assert payload["running_pause_requested" if pausing else "running_unmarked"] == 1
        else:
            ok, message = await invoke(pool, 1)
            assert ok
            assert ("запросов на паузу для идущих: 1" if pausing
                    else "у идущих отменён запрос на паузу: 1") in message
        queued, running, stranger = await snapshot()
        assert (queued["status"], queued["acct_wait_since"]) == (ending, None)
        assert (running["status"], running["pause_requested"]) == ("running", pausing)
        assert stranger == before[2]
        for current, old in zip((queued, running), before):
            for field in ("scheduled_for", "done_items", "result"):
                assert current[field] == old[field]

        # Only a waiting-for-approval flag changes; do not report a running operation.
        await pool.execute("TRUNCATE operation_queue")
        await pool.execute("""
            INSERT INTO operation_queue VALUES
            (4, 1, 'waiting_approval', $1, NULL, now(), 0, NULL),
            (5, 2, 'running', $1, NULL, now(), 0, NULL)
        """, not pausing)
        if surface == "miniapp":
            reply = await _request(pool, action, True, monkeypatch)
            payload = json.loads(reply.body)
            assert reply.status == 200 and payload["ok"] is True
            assert payload["paused" if pausing else "resumed"] == 0
            assert payload["pause_requested" if pausing else "unmarked"] == 1
            assert payload["running_pause_requested" if pausing else "running_unmarked"] == 0
        else:
            ok, message = await invoke(pool, 1)
            assert ok and "отметки паузы" in message
            assert "идущ" not in message
        waiting, foreign = await snapshot()
        assert (waiting["status"], waiting["pause_requested"]) == ("waiting_approval", pausing)
        assert (foreign["status"], foreign["pause_requested"]) == ("running", not pausing)
