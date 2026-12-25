"""Signed read preview must not include unselected or unowned channels."""
import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from services import mini_app_api, mini_app_channels
from services.mini_app_auth import make_token
from tests.isolated_migrated_pg import migrated_local_dsn  # noqa: F401

OWNER, OTHER = 873901, 873902
A, B, C, D, EMPTY = -1000000000101, 820012, 820013, 820014, 820015


async def seed(pool):
    for owner, channel, title in [(OWNER,A,"A"),(OWNER,B,"B"),(OWNER,C,"UNSELECTED"),
                                  (OTHER,D,"FOREIGN"),(OTHER,A,"FOREIGN-SAME-ID"),(OWNER,EMPTY,"EMPTY")]:
        await pool.execute(
            "INSERT INTO managed_channels(owner_id,channel_id,title,acc_id) VALUES($1,$2,$3,7)",
            owner, channel, title)
        if channel != EMPTY:
            await pool.execute(
                "INSERT INTO channel_scheduled_posts(owner_id,channel_id,acc_id,slot_at,text_head,status) "
                "VALUES($1,$2,7,now()+interval '1 day',$3,'scheduled')", owner, channel, title)


@pytest.mark.asyncio
async def test_selected_preview_exact_rows_and_page_count(migrated_local_dsn, monkeypatch):
    secret = "100000:synthetic-scheduled-selection"
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: secret)
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=4) as pool:
        await seed(pool)
        before = [dict(r) for r in await pool.fetch("SELECT * FROM channel_scheduled_posts ORDER BY id")]
        app = web.Application()
        mini_app_channels.setup_routes(app, pool)
        path = "/api/miniapp/channels/scheduled_posts"
        headers = {"Authorization": "Bearer " + make_token(OWNER, secret, sid="selected-schedule")}
        async with TestClient(TestServer(app)) as client:
            assert (await client.get(path, params={"channel_ids": f"{A},{B}"})).status == 401
            response = await client.get(path, params={"channel_ids": f"{A},{B}"}, headers=headers)
            assert response.status == 200
            data = await response.json()
            assert data["ok"] is True and data["total"] == 2 and data["selection"] == [str(A),str(B)]
            assert {r["channel_id"] for r in data["items"]} == {A,B}
            assert {r["text"] for r in data["items"]} == {"A","B"}
            partial = await (await client.get(path, params={"channel_ids": f"{A},{B}","limit": 1}, headers=headers)).json()
            assert partial["total"] == 2 and len(partial["items"]) == 1
            empty = await (await client.get(path, params={"channel_ids": str(EMPTY)}, headers=headers)).json()
            assert empty == {"ok": True, "items": [], "total": 0, "selection": [str(EMPTY)]}
            # Legacy global and scalar remain owner-scoped with the old response.
            global_result = await (await client.get(path, headers=headers)).json()
            assert global_result["total"] == 3 and "selection" not in global_result
            single = await (await client.get(path, params={"channel_id": str(A)}, headers=headers)).json()
            assert single["total"] == 1 and single["items"][0]["channel_id"] == A
            unowned = await client.get(path, params={"channel_ids": f"{A},{D}"}, headers=headers)
            assert unowned.status == 403
            assert "items" not in await unowned.json()
            unknown = await client.get(path, params={"channel_ids": "9223372036854775807"}, headers=headers)
            assert unknown.status == 403
        assert [dict(r) for r in await pool.fetch("SELECT * FROM channel_scheduled_posts ORDER BY id")] == before


@pytest.mark.asyncio
async def test_selected_preview_rejects_ambiguous_ids(migrated_local_dsn, monkeypatch):
    secret = "100000:synthetic-invalid-selection"
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: secret)
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=4) as pool:
        await seed(pool)
        app = web.Application()
        mini_app_channels.setup_routes(app, pool)
        path = "/api/miniapp/channels/scheduled_posts"
        headers = {"Authorization": "Bearer " + make_token(OWNER, secret, sid="selected-schedule")}
        bad = [
            [("channel_ids", "")],
            [("channel_ids", f"{A},")],
            [("channel_ids", f"{A},{A}")],
            [("channel_ids", "0")],
            [("channel_ids", "-0")],
            [("channel_ids", "+12")],
            [("channel_ids", "012")],
            [("channel_ids", "12e2")],
            [("channel_ids", "9223372036854775808")],
            [("channel_ids", "-9223372036854775809")],
            [("channel_ids", ",".join(str(i) for i in range(1,52)))],
            [("channel_ids", str(A)), ("channel_id", "")],
            [("channel_ids", str(A)), ("channel_ids", str(B))],
        ]
        async with TestClient(TestServer(app)) as client:
            for params in bad:
                response = await client.get(path, params=params, headers=headers)
                assert response.status == 400, params
                assert "items" not in await response.json()


@pytest.mark.asyncio
async def test_selected_membership_and_page_share_read_only_snapshot(migrated_local_dsn):
    from contextlib import asynccontextmanager
    from services import scheduled_fill

    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=4) as pg:
        await seed(pg)
        checked = []

        class Connection:
            def __init__(self, conn):
                self.conn = conn

            def transaction(self, **kwargs):
                assert kwargs == {"isolation": "repeatable_read", "readonly": True}
                return self.conn.transaction(**kwargs)

            async def fetch(self, query, *args):
                rows = await self.conn.fetch(query, *args)
                if "SELECT DISTINCT channel_id FROM managed_channels" in query:
                    assert await self.conn.fetchval("SHOW transaction_isolation") == "repeatable read"
                    assert await self.conn.fetchval("SHOW transaction_read_only") == "on"
                    # Independent writer in this disposable database changes
                    # membership and page data after the read snapshot exists.
                    await pg.execute("DELETE FROM managed_channels WHERE owner_id=$1 AND channel_id=$2", OWNER, B)
                    await pg.execute(
                        "INSERT INTO channel_scheduled_posts(owner_id,channel_id,acc_id,slot_at,text_head,status) "
                        "VALUES($1,$2,7,now()+interval '2 days','LATER','scheduled')", OWNER, A)
                    checked.append(True)
                return rows

            async def fetchval(self, *args):
                return await self.conn.fetchval(*args)

        class Pool:
            @asynccontextmanager
            async def acquire(self):
                async with pg.acquire() as conn:
                    yield Connection(conn)

        items, total = await scheduled_fill.list_upcoming(Pool(), OWNER, None, channel_ids=[A,B], limit=10)
        assert checked == [True]
        assert total == 2 and {r["text"] for r in items} == {"A", "B"}
        with pytest.raises(PermissionError):
            await scheduled_fill.list_upcoming(pg, OWNER, None, channel_ids=[A,B], limit=10)
        items, total = await scheduled_fill.list_upcoming(pg, OWNER, None, channel_ids=[A], limit=10)
        assert total == 2 and {r["text"] for r in items} == {"A","LATER"}
