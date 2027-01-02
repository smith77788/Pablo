"""Defensive dialog ownership: mismatches never return prior-owner history."""
import asyncio
import os
from unittest.mock import AsyncMock

import pytest

from services import bot_sales_persona as bsp

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pg = pytest.mark.skipif(not DSN, reason="изолированный PostgreSQL")


async def fixture(conn, bot_id, owner_id):
    # Use the exact current schema with private temp tables and sequence.
    await conn.execute("""
        CREATE TEMP TABLE bot_sales_dialogs (LIKE public.bot_sales_dialogs INCLUDING ALL);
        CREATE TEMP SEQUENCE fixture_dialog_id START 1000;
        ALTER TABLE bot_sales_dialogs ALTER COLUMN id SET DEFAULT nextval('fixture_dialog_id');
    """)
    await conn.execute("""
        INSERT INTO bot_sales_dialogs(id,bot_id,customer_chat_id,owner_id,history,prefs,
            last_at,handed_off)
        VALUES(101,$1,9001,$2,'[{"role":"user","content":"fixture private"}]',
            '{"marker":"fixture private"}','2026-12-31T00:00:00Z',TRUE)
    """, bot_id, owner_id)


@pg
@pytest.mark.parametrize("bot_id", [7001, -7001])
def test_foreign_dialog_is_denied_without_touching_record(bot_id):
    import asyncpg

    async def run():
        conn = await asyncpg.connect(DSN)
        try:
            await fixture(conn, bot_id, 11)
            before = dict(await conn.fetchrow("SELECT * FROM bot_sales_dialogs WHERE id=101"))
            # The uniqueness key belongs to the old owner. The new request
            # must not read it, change last_at, or disclose its contents.
            with pytest.raises(PermissionError):
                await bsp.get_or_create_dialog(conn, bot_id, 9001, 22, None)
            after = dict(await conn.fetchrow("SELECT * FROM bot_sales_dialogs WHERE id=101"))
            assert before == after
            assert await conn.fetchval("SELECT count(*) FROM bot_sales_dialogs") == 1
            own = await bsp.get_or_create_dialog(conn, bot_id, 9001, 11, None)
            assert own["id"] == 101 and own["owner_id"] == 11
            fresh = await bsp.get_or_create_dialog(conn, bot_id, 9002, 22, None)
            assert fresh["owner_id"] == 22 and fresh["id"] >= 1000
            assert (await bsp.get_or_create_dialog(conn, bot_id, 9002, 22, None))["id"] == fresh["id"]
        finally:
            await conn.close()
    asyncio.run(run())


@pg
@pytest.mark.parametrize("owner_id,forward", [(11,True),(22,False)])
def test_forwarding_flag_is_owner_scoped(monkeypatch, owner_id, forward):
    import asyncpg
    # Exercise the read operation only. No seller or messaging workflow runs.
    monkeypatch.setattr(bsp, "_handle_turn", AsyncMock(return_value={
        "reply": "synthetic", "silent": False, "handoff": False,
    }))
    async def run():
        conn = await asyncpg.connect(DSN)
        try:
            await fixture(conn, 7001, 11)
            result = await bsp.handle_incoming(conn, 7001, owner_id, 9001, "fixture")
            assert bool(result.get("forward_to_staff")) is forward
        finally:
            await conn.close()
    asyncio.run(run())


@pytest.mark.parametrize("persona,passed", [
    ({"id":501,"owner_id":11,"is_active":True},True),
    ({"id":502,"is_active":True},True),
    ({"id":503,"owner_id":11,"is_active":True},False),
])
def test_mismatched_or_unproven_persona_does_not_enter_dialog(monkeypatch,persona,passed):
    read = AsyncMock(side_effect=AssertionError("dialog read not authorized"))
    monkeypatch.setattr(bsp,"get_or_create_dialog",read)
    monkeypatch.setattr(bsp,"get_persona_for_bot",AsyncMock(return_value=persona))
    async def run():
        kwargs = {"persona":persona} if passed else {}
        result = await bsp.handle_incoming(None,7001,22,9001,"fixture",**kwargs)
        assert result is None
        read.assert_not_awaited()
    asyncio.run(run())
