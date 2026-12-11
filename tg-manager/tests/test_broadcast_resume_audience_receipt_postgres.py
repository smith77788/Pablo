"""A historical audience receipt must not turn into a broader audience after restart."""
import json
from unittest.mock import Mock

import asyncpg
import pytest

from tests.isolated_migrated_pg import migrated_local_dsn  # noqa: F401


@pytest.mark.asyncio
@pytest.mark.parametrize("legacy_projection", [False, True])
async def test_restart_does_not_forward_an_unconfirmed_audience(legacy_projection, migrated_local_dsn, monkeypatch):
    from database import db
    from services import broadcaster

    conn = await asyncpg.connect(migrated_local_dsn)
    owner, bot = 97720001, 97720011
    try:
        await conn.execute(
            "INSERT INTO managed_bots(token, bot_id, username, is_active, added_by) "
            "VALUES('synthetic-not-a-token',$1,'audience_fixture_bot',TRUE,$2)", bot, owner)
        values = {
            "all": (None, None), "some": ("[731001,731002]", [731001,731002]), "empty": ("[]", []),
            "null": ("null", None), "object": ('{"unexpected": []}', None),
            "scalar": ("15", None), "text": ('"[731003]"', None),
            "bool": ("[true]", None), "overflow": ("[9223372036854775808]", None),
            "mixed": ('[731001,"731002"]', None), "zero": ("[0]", None),
        }
        ids = {}
        for label, (stored, _) in values.items():
            ids[label] = await conn.fetchval(
                "INSERT INTO broadcasts(bot_id, created_by, message_text, total_users, status, "
                "target_user_ids, sent_count, failed_count) "
                "VALUES($1,$2,'fixture content',2,'running',$3::jsonb,1,0) RETURNING id",
                bot, owner, stored,
            )
        already_stopped = await conn.fetchval(
            "INSERT INTO broadcasts(bot_id,created_by,message_text,status) "
            "VALUES($1,$2,'fixture stop','pending') RETURNING id", bot, owner)
        await conn.execute(
            "INSERT INTO operation_queue(owner_id,op_type,status,params) "
            "VALUES($1,'run_broadcast','cancelled',$2::jsonb)",
            owner, json.dumps({"broadcast_id": already_stopped}),
        )
        if legacy_projection:
            # On this disposable database only, force the compatibility SELECT.
            await conn.execute("ALTER TABLE broadcasts DROP COLUMN silent")
        before = await conn.fetch(
            "SELECT id,status,sent_count,failed_count,target_user_ids FROM broadcasts "
            "WHERE id=ANY($1::bigint[]) ORDER BY id", list(ids.values()))

        # Startup only reaches a recorder, never an executor or transport.
        recorder = Mock()
        monkeypatch.setattr(broadcaster, "start", recorder)
        expected = {ids[k]: values[k][1] for k in ("all","some","empty")}
        for decoded in (False, True):
            if decoded:
                await conn.set_type_codec("jsonb", schema="pg_catalog", encoder=json.dumps, decoder=json.loads)
            recorder.reset_mock()
            await broadcaster.resume_interrupted(conn)
            assert {call.args[2]: call.args[7] for call in recorder.call_args_list} == expected
            assert recorder.call_count == len(expected)
        await conn.reset_type_codec("jsonb", schema="pg_catalog")
        evidence = await conn.fetch(
            "SELECT id,status,sent_count,failed_count,target_user_ids FROM broadcasts "
            "WHERE id=ANY($1::bigint[]) ORDER BY id", list(ids.values()))
        assert evidence == before
        assert await conn.fetchval("SELECT status FROM broadcasts WHERE id=$1", already_stopped) == "cancelled"
    finally:
        await conn.close()


@pytest.mark.asyncio
async def test_create_broadcast_preserves_explicit_empty_audience(migrated_local_dsn):
    from database import db

    conn = await asyncpg.connect(migrated_local_dsn)
    try:
        await conn.execute(
            "INSERT INTO managed_bots(token,bot_id,username,added_by) "
            "VALUES('synthetic-not-a-token',97720011,'audience_fixture_bot',97720001)")
        empty = await db.create_broadcast(
            conn, 97720011, "fixture", 0, 97720001, target_user_ids=[])
        all_subscribers = await db.create_broadcast(
            conn, 97720011, "fixture", 0, 97720001, target_user_ids=None)
        assert empty != all_subscribers
        rows = await conn.fetch(
            "SELECT id,target_user_ids::text AS receipt FROM broadcasts WHERE bot_id=97720011")
        assert {row["id"]: row["receipt"] for row in rows} == {empty: "[]", all_subscribers: None}
        recovery = await db.get_interrupted_broadcasts(conn)
        assert {row["id"]: row["target_user_ids"] for row in recovery} == {
            empty: [], all_subscribers: None,
        }
    finally:
        await conn.close()
