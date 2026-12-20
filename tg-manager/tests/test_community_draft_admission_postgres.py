"""Draft authorization and its operation must share one durable admission."""
import asyncio
from datetime import UTC, datetime, timedelta

import asyncpg
import pytest

from tests.isolated_migrated_pg import migrated_local_dsn  # noqa: F401


@pytest.mark.asyncio
async def test_draft_pending_and_rollback_share_one_transaction(monkeypatch, migrated_local_dsn):  # noqa: F811
    from bot.utils import subscription
    from services import community_ai, immunity_engine, op_submit_wake
    from services.organism import spine

    async def yes(*args, **kwargs):
        return True

    async def noop(*args, **kwargs):
        return None

    monkeypatch.setattr(subscription, "require_plan", yes)
    monkeypatch.setattr(immunity_engine, "check_policy", noop)
    monkeypatch.setattr(spine, "emit", noop)
    wakes = []
    monkeypatch.setattr(op_submit_wake, "poke", lambda: wakes.append(1))
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=5) as pool:
        owner = 987091
        cid = await pool.fetchval("INSERT INTO cb_communities(owner_id,tg_chat_id) VALUES($1,-729) RETURNING id", owner)
        com = {"id": cid, "owner_id": owner}

        async def draft():
            return await pool.fetchval(
                "INSERT INTO cb_ai_drafts(community_id,kind,body) VALUES($1,'fixture','synthetic') RETURNING id", cid)

        did = await draft()
        when = datetime.now(UTC) + timedelta(hours=3)
        await pool.execute("""CREATE FUNCTION fixture_reject_queue() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN RAISE check_violation USING MESSAGE='synthetic queue rejection'; END $$;
            CREATE TRIGGER fixture_queue_reject BEFORE INSERT ON operation_queue
            FOR EACH ROW EXECUTE FUNCTION fixture_reject_queue();""")
        with pytest.raises(asyncpg.CheckViolationError):
            await community_ai.approve_and_publish(pool, com, did, scheduled_for=when)
        assert tuple(await pool.fetchrow("SELECT status,scheduled_for,op_id FROM cb_ai_drafts WHERE id=$1", did)) == (
            "draft", None, None)
        assert await pool.fetchval("SELECT count(*) FROM operation_queue") == 0
        await pool.execute("DROP TRIGGER fixture_queue_reject ON operation_queue")

        first, second = await asyncio.gather(*(
            community_ai.approve_and_publish(pool, com, did, scheduled_for=when) for _ in range(2)))
        assert first == second
        assert tuple(await pool.fetchrow("SELECT status,scheduled_for,op_id FROM cb_ai_drafts WHERE id=$1", did)) == (
            "scheduled", when, first)
        row = await pool.fetchrow("""SELECT owner_id, params->>'community_id' AS cid,
            params->>'id' AS did, params->>'target' AS target, scheduled_for, status
            FROM operation_queue WHERE id=$1""", first)
        assert tuple(row) == (owner, str(cid), str(did), "draft", when, "pending")
        with pytest.raises(ValueError):
            await community_ai.approve_and_publish(pool, com, did, scheduled_for=when + timedelta(hours=1))
        with pytest.raises(ValueError):
            await community_ai.approve_and_publish(pool, {**com, "owner_id": owner+1}, did, scheduled_for=when)

        immediate = await draft()
        count = await pool.fetchval("SELECT count(*) FROM operation_queue")
        await pool.execute("UPDATE cb_ai_drafts SET status='scheduled' WHERE id=$1", immediate)
        with pytest.raises(ValueError):
            await community_ai.approve_and_publish(pool, com, immediate)
        assert await pool.fetchval("SELECT count(*) FROM operation_queue") == count
        assert not wakes
        await pool.execute("UPDATE cb_ai_drafts SET status='draft' WHERE id=$1", immediate)
        now_op = await community_ai.approve_and_publish(pool, com, immediate)
        assert wakes == [1]
        assert now_op == await community_ai.approve_and_publish(pool, com, immediate)
        assert wakes == [1]
        assert await pool.fetchval(
            "SELECT count(*) FROM cb_mod_log WHERE community_id=$1", cid) == 2

        unknown = await draft()
        await pool.execute("""INSERT INTO operation_queue(owner_id,op_type,status,params,scheduled_for)
            VALUES($1,'community_publish','pending',jsonb_build_object(
                 'community_id',$2::bigint,'target','draft','id',$3::bigint),$4)""",
            owner, cid, unknown, when - timedelta(hours=1))
        with pytest.raises(ValueError, match="историю"):
            await community_ai.approve_and_publish(pool, com, unknown, scheduled_for=when)
        assert await pool.fetchval("SELECT status FROM cb_ai_drafts WHERE id=$1", unknown) == "draft"

        failed_binding = await draft()
        await pool.execute("""CREATE FUNCTION fixture_reject_bind() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN RAISE check_violation USING MESSAGE='synthetic draft binding rejection'; END $$;
            CREATE TRIGGER fixture_bind_reject BEFORE UPDATE OF op_id ON cb_ai_drafts
            FOR EACH ROW EXECUTE FUNCTION fixture_reject_bind();""")
        before = await pool.fetchval("SELECT count(*) FROM operation_queue")
        with pytest.raises(asyncpg.CheckViolationError):
            await community_ai.approve_and_publish(pool, com, failed_binding)
        assert await pool.fetchval("SELECT count(*) FROM operation_queue") == before
        assert await pool.fetchval("SELECT status FROM cb_ai_drafts WHERE id=$1", failed_binding) == "draft"
        assert wakes == [1]

        await pool.execute("""CREATE OR REPLACE FUNCTION fixture_reject_bind()
            RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN RETURN NULL; END $$;""")
        with pytest.raises(RuntimeError, match="binding was not recorded"):
            await community_ai.approve_and_publish(pool, com, failed_binding)
        assert await pool.fetchval("SELECT count(*) FROM operation_queue") == before
        assert not await pool.fetchval("SELECT op_id FROM cb_ai_drafts WHERE id=$1", failed_binding)


@pytest.mark.asyncio
async def test_lost_commit_ack_does_not_queue_or_charge_twice(monkeypatch, migrated_local_dsn):  # noqa: F811
    from bot.utils import subscription
    from services import (
        community_ai,
        immunity_engine,
        op_submit_wake,
        operation_bus,
        trial,
    )
    from services.organism import spine

    async def no(*args, **kwargs):
        return False

    immunity = None

    async def policy(*args, **kwargs):
        return immunity

    async def fail_audit(*args, **kwargs):
        return None

    monkeypatch.setattr(subscription, "require_plan", no)
    monkeypatch.setattr(trial, "maybe_grant", no)
    monkeypatch.setattr(immunity_engine, "check_policy", policy)
    monkeypatch.setattr(spine, "emit", fail_audit)
    monkeypatch.setenv("QUOTA_FREE_OPS_MONTH", "1")
    wakes = []
    monkeypatch.setattr(op_submit_wake, "poke", lambda: wakes.append(1))

    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=4) as pool:
        owner = 987092
        cid = await pool.fetchval("INSERT INTO cb_communities(owner_id,tg_chat_id) VALUES($1,-730) RETURNING id", owner)
        com = {"id": cid, "owner_id": owner}
        did = await pool.fetchval(
            "INSERT INTO cb_ai_drafts(community_id,kind,body) VALUES($1,'fixture','synthetic') RETURNING id", cid)
        immunity = {"action": "block", "reason": "synthetic policy denial"}
        with pytest.raises(operation_bus.ImmunityBlockedError):
            await community_ai.approve_and_publish(pool, com, did)
        assert await pool.fetchval("SELECT count(*) FROM operation_queue") == 0
        assert await pool.fetchval("SELECT count(*) FROM free_op_usage") == 0
        immunity = None

        from contextlib import asynccontextmanager

        class CommitWithoutAck:
            @asynccontextmanager
            async def acquire(self):
                async with pool.acquire() as conn:
                    class Connection:
                        def __getattr__(self, name):
                            return getattr(conn, name)

                        @asynccontextmanager
                        async def transaction(self):
                            async with conn.transaction():
                                yield
                            raise ConnectionError("synthetic lost commit acknowledgement")

                    yield Connection()

        with pytest.raises(ConnectionError, match="synthetic"):
            await community_ai.approve_and_publish(CommitWithoutAck(), com, did)
        row = await pool.fetchrow("SELECT status,op_id FROM cb_ai_drafts WHERE id=$1", did)
        assert row["status"] == "approved"
        assert row["op_id"] is not None and not wakes
        immunity = {"action": "block", "reason": "synthetic later pause"}
        assert await community_ai.approve_and_publish(pool, com, did) == row["op_id"]
        assert await pool.fetchval("SELECT count(*) FROM operation_queue") == 1
        assert await pool.fetchval("SELECT used FROM free_op_usage WHERE owner_id=$1", owner) == 1
        assert not wakes
