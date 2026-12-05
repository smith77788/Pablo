"""Read-only description plans: candidate rules, parity and owner scoping."""
from __future__ import annotations

import os
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from services.channel_description_rollout import preview


def channel(channel_id, *, about=None, kind="channel", creator=True, admin=True,
            link=1, active=True):
    return {"channel_id": channel_id, "title": f"channel {channel_id}", "type": kind,
            "about": about, "is_creator": creator, "is_admin": admin,
            "linked_account_id": link, "linked_account_active": active}


@pytest.mark.asyncio
async def test_canary_is_first_difference_then_unknown_never_an_exact_match():
    big = 9007199254740993
    pool = SimpleNamespace(fetch=AsyncMock())
    pool.fetch.return_value = [
        channel(8, about="target suffix"),
        channel(7, about="target", kind="broadcast", admin=None),
        channel(6),
        channel(big, about=""),
    ]
    plan = await preview(pool, 301, [6, 7, 8, 6, big, 404], "target")
    pool.fetch.assert_awaited_once()
    sql, owner, ids = pool.fetch.await_args.args
    assert (owner, ids) == (301, [6, 7, 8, big, 404])
    assert sql.lstrip().startswith("SELECT") and "c.channel_id=ANY($2::bigint[])" in sql
    assert [i["id"] for i in plan["items"]] == ["6", "7", "8", str(big), "404"]
    assert [i["snapshot_comparison"] for i in plan["items"]] == [
        "unknown", "same", "different", "different", "unknown"
    ]
    assert plan["canary_id"] == "8"
    assert plan["totals"] == {"requested": 5, "candidate": 4, "manual_check": 0, "unavailable": 1}
    assert plan["applied"] is False and plan["telegram_verified"] is False
    assert all(item["telegram_rights"] == "unverified" for item in plan["items"])
    assert (await preview(pool, 301, [7, 6], "target"))["canary_id"] == "6"
    assert (await preview(pool, 301, [7], "target"))["canary_id"] is None
    assert (await preview(pool, 301, [big], ""))["canary_id"] is None


@pytest.mark.asyncio
async def test_non_owner_roles_and_non_channels_never_become_candidates():
    pool = SimpleNamespace(fetch=AsyncMock())
    pool.fetch.return_value = [
        channel(1, creator=False), channel(2, admin=False),
        channel(3, creator=None, admin=None), channel(4, kind="group"),
        channel(5, kind=None), channel(6, link=None, active=None),
        channel(7, active=False), channel(8, active=None),
    ]
    plan = await preview(pool, 1, list(range(1, 9)), "new")
    assert [i["status"] for i in plan["items"]] == [
        "manual_check", "manual_check", "manual_check", "unavailable",
        "manual_check", "unavailable", "manual_check", "manual_check",
    ]
    assert plan["canary_id"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize(("ids", "target"), [
    ([], "valid"), ([1] * 51, "valid"), ([True], "valid"),
    (["1"], "valid"), ([2**63], "valid"), ([-(2**63)-1], "valid"),
    ([1], "аб" * 128), ([1], None), ([1], "bad\x00text"), ([1], "\ud800"),
])
async def test_invalid_preview_never_queries(ids, target):
    pool = SimpleNamespace(fetch=AsyncMock())
    with pytest.raises(ValueError):
        await preview(pool, 1, ids, target)
    pool.fetch.assert_not_awaited()


@pytest.mark.asyncio
async def test_valid_boundaries():
    pool = SimpleNamespace(fetch=AsyncMock())
    pool.fetch.return_value = []
    ids = [-(2**63), 2**63-1, *range(48)]
    plan = await preview(pool, 1, ids, "д" * 255)
    assert plan["totals"] == {"requested": 50, "candidate": 0, "manual_check": 0, "unavailable": 50}


@pytest.mark.asyncio
async def test_postgres_owner_and_link_isolation():
    dsn = os.getenv("INFRAGRAM_TEST_DSN")
    if not dsn:
        pytest.skip("Requires disposable PostgreSQL via INFRAGRAM_TEST_DSN")
    import asyncpg

    conn = await asyncpg.connect(dsn)
    try:
        # Connection-local fixtures never modify existing application tables.
        await conn.execute("""
            CREATE TEMP TABLE managed_channels (
                owner_id bigint, channel_id bigint, acc_id integer, title text,
                type text, about text, is_creator boolean, is_admin boolean
            );
            CREATE TEMP TABLE tg_accounts (
                id integer PRIMARY KEY, owner_id bigint, is_active boolean
            );
            INSERT INTO tg_accounts VALUES (1,301,true), (2,302,true), (3,301,false);
            INSERT INTO managed_channels VALUES
                (301,1,1,'own-title','channel','old',true,true),
                (302,1,2,'foreign-duplicate-title','channel','hidden',true,true),
                (302,2,2,'foreign-only-title','channel','secret',true,true),
                (301,3,2,'own-stale-link','channel','old',true,true),
                (301,4,3,'own-disabled-link','channel',NULL,true,true);
        """)
        async with conn.transaction(readonly=True):
            original = await conn.fetch("SELECT * FROM managed_channels ORDER BY owner_id, channel_id")
            plan = await preview(conn, 301, [2, 999, 1, 3, 4], "new")
            assert [i["title"] for i in plan["items"]] == [
                None, None, "own-title", "own-stale-link", "own-disabled-link",
            ]
            foreign, missing, own, foreign_link, disabled = plan["items"]
            assert {**foreign, "id": missing["id"]} == missing
            assert own["status"] == "candidate" and plan["canary_id"] == "1"
            assert foreign_link["reason"] == "account_not_linked"
            assert disabled["status"] == "manual_check"
            assert (await preview(conn, 302, [1], "new"))["items"][0]["title"] == "foreign-duplicate-title"
            assert original == await conn.fetch("SELECT * FROM managed_channels ORDER BY owner_id, channel_id")
    finally:
        await conn.close()
