"""Real SQL, synthetic catalogue and account reads; no Telegram connection."""
from __future__ import annotations

import os

import asyncpg
import pytest


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["changed", "unchanged", "absent", "write_rejected"])
async def test_catalogue_count_receipt_uses_database_outcome(monkeypatch, case):
    dsn = os.environ.get("INFRAGRAM_TEST_DSN")
    if not dsn:
        pytest.skip("requires disposable PostgreSQL")
    from services import account_manager, op_worker, resource_selector

    requested = 65000 if case == "write_rejected" else 765
    before = requested if case == "unchanged" else 111
    peer, owner, other_owner, op_id = 123451, 16001, 16002, 741001
    read_calls = []
    released = []

    async def select(_pool, selected_owner, **_opts):
        assert selected_owner == owner
        return [{"id": 101, "session_str": "synthetic", "owner_id": owner}]

    async def claim(ids):
        return ids

    async def release(ids):
        released.extend(ids)

    async def dialogs(session, *, limit, _acc):
        assert session == "synthetic" and _acc["owner_id"] == owner and limit == 300
        return [{"id": peer, "title": "Fixture", "type": "channel", "access_hash": 1,
                 "username": "fixture", "members": 0, "is_admin": True, "is_creator": False}]

    async def counters(session, ids, *, _acc, limit):
        assert session == "synthetic" and _acc["owner_id"] == owner and limit > 0
        read_calls.append(tuple(ids))
        return {peer: {"members_count": requested}}

    monkeypatch.setattr(resource_selector, "select_all_active", select)
    monkeypatch.setattr(op_worker, "try_claim_accounts", claim)
    monkeypatch.setattr(op_worker, "release_accounts", release)
    monkeypatch.setattr(op_worker, "_cancel_cache", {})
    monkeypatch.setattr(account_manager, "get_dialogs", dialogs)
    monkeypatch.setattr(account_manager, "get_channels_full_info", counters)

    conn = await asyncpg.connect(dsn)
    try:
        # Session-only tables never share rows or schema with other tests.
        await conn.execute("""
            CREATE TEMP TABLE managed_channels (
                owner_id bigint NOT NULL, channel_id bigint NOT NULL,
                title text, username text, members_count integer CHECK (members_count < 10000),
                type text, access_hash bigint, is_admin boolean, is_creator boolean,
                PRIMARY KEY (owner_id, channel_id)
            );
            CREATE TEMP TABLE operation_queue (
                id bigint PRIMARY KEY, status text NOT NULL, total_items int, done_items int
            );
        """)
        await conn.execute("INSERT INTO operation_queue VALUES ($1,'running',0,0)", op_id)
        insert = """INSERT INTO managed_channels
                    VALUES ($1,$2,'Fixture','fixture',$3,'channel',1,TRUE,FALSE)"""
        if case != "absent":
            await conn.execute(insert, owner, peer, before)
        await conn.execute(insert, other_owner, peer, 222)

        result = await op_worker._exec_reclassify_channels(
            conn, None, op_id, owner, {"prune": False})
        rows = await conn.fetch("SELECT owner_id, members_count FROM managed_channels ORDER BY owner_id")
        counts = {r["owner_id"]: r["members_count"] for r in rows}
        progress = await conn.fetchrow("SELECT total_items,done_items FROM operation_queue WHERE id=$1", op_id)
        assert tuple(progress.values()) == (1, 1)
        assert counts[other_owner] == 222 and read_calls == [(peer,)] and released == [101]
        if case == "changed":
            assert counts[owner] == requested and result["members_refreshed"] == 1
        elif case == "write_rejected":
            assert counts[owner] == before and result["status"] == "partial"
            assert result["members_refreshed"] == 0
            assert "Запись числа участников не подтверждена" in result["summary"]
            assert "совпали" not in result["summary"]
        else:
            assert counts.get(owner) == (before if case == "unchanged" else None)
            assert result["members_refreshed"] == 0
            assert "запись не изменила ни одной строки" in result["summary"]
            assert "совпали" not in result["summary"]
    finally:
        await conn.close()
