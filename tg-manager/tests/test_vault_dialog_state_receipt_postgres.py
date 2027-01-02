"""Actual PostgreSQL receipts for Vault state (isolated INFRAGRAM_TEST_DSN only)."""
from __future__ import annotations

import logging
import os
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock

import asyncpg
import pytest
import pytest_asyncio
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from services import mini_app_api as api
from services import mini_app_vault, owner_sessions
from services import vault_dialogs as vd
from services.mini_app_auth import make_token

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(not DSN, reason="requires isolated INFRAGRAM_TEST_DSN")

OWNER = 7100730991
OTHER = 7300730991
PEER = 7200730991
SIGN = "fixture-dialog-state-postgres"
MARKER = "fixture-private-update-ack-lost"
PATH = f"/api/miniapp/vault/chat/{PEER}/state"


@pytest_asyncio.fixture
async def pool():
    # This suite is run with the same isolated fixture DB as existing Vault PG
    # tests. The schema is applied by the integration runner, not production.
    p = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
    try:
        await p.execute("DELETE FROM vault_chat_state WHERE owner_id = ANY($1::bigint[])",
                        [OWNER, OTHER])
        yield p
    finally:
        await p.execute("DELETE FROM vault_chat_state WHERE owner_id = ANY($1::bigint[])",
                        [OWNER, OTHER])
        await p.close()


@asynccontextmanager
async def signed_client(pool, monkeypatch):
    monkeypatch.setattr(api, "_bot_token", lambda: SIGN)
    monkeypatch.setattr(api, "_is_admin", lambda uid: uid == OWNER)
    monkeypatch.setattr(owner_sessions, "_REVOKED", set())
    app = web.Application()
    mini_app_vault.setup_routes(app, pool)
    async with TestClient(TestServer(app)) as client:
        yield client


def token(uid=OWNER):
    return {"Authorization": "Bearer " + make_token(uid, SIGN, sid="fixture-dialog-state-pg")}


@pytest.mark.asyncio
async def test_actual_partial_state_and_owner_scope(pool, monkeypatch):
    await pool.execute(
        "INSERT INTO vault_chat_state(owner_id,chat_id,archived,note) VALUES($1,$2,TRUE,'fixture-old')",
        OWNER, PEER)
    await pool.execute(
        "INSERT INTO vault_chat_state(owner_id,chat_id,pinned,note) VALUES($1,$2,TRUE,'fixture-other')",
        OTHER, PEER)
    async with signed_client(pool, monkeypatch) as client:
        invalid = await client.post(PATH, json={"pinned": True, "handled": "bad"}, headers=token())
        assert invalid.status == 400
        initial = await vd.get_state(pool, OWNER, PEER)
        assert initial["pinned"] is False and initial["note"] == "fixture-old"
        forbidden = await client.post(PATH + f"?owner_id={OTHER}", json={"pinned": False}, headers=token())
        assert forbidden.status == 403
        receipt = await client.post(PATH, json={"pinned": True, "read": True,
            "handled": True, "muted": False, "note": "fixture-new"}, headers=token())
        assert receipt.status == 200
        state = (await receipt.json())["state"]
        assert state == await vd.get_state(pool, OWNER, PEER)
        assert state["pinned"] is True and state["archived"] is True
        assert state["read_at"] and state["handled_at"]
        assert state["note"] == "fixture-new"
        foreign = await vd.get_state(pool, OTHER, PEER)
        assert foreign["pinned"] is True and foreign["note"] == "fixture-other"
        assert foreign["read_at"] is None and foreign["handled_at"] is None
        cleared = await client.post(PATH, json={"handled": False, "note": ""}, headers=token())
        assert cleared.status == 200
        assert (await cleared.json())["state"] == await vd.get_state(pool, OWNER, PEER)
        existing = await vd.get_state(pool, OWNER, PEER)
        assert existing["pinned"] is True and existing["read_at"]
        assert existing["handled_at"] is None and existing["note"] == ""


class LostReceiptPool:
    """Actual autocommit succeeds, then the caller loses the update result."""
    def __init__(self, pool):
        self.pool = pool
        self.updates = 0

    async def execute(self, *args):
        return await self.pool.execute(*args)

    async def fetchrow(self, query, *args):
        record = await self.pool.fetchrow(query, *args)
        if query.startswith("UPDATE vault_chat_state"):
            self.updates += 1
            raise ConnectionError(MARKER)
        return record


@pytest.mark.asyncio
async def test_committed_update_lost_receipt_is_unknown_and_not_replayed(pool, monkeypatch, caplog):
    fixture = LostReceiptPool(pool)
    with caplog.at_level(logging.DEBUG):
        async with signed_client(fixture, monkeypatch) as client:
            response = await client.post(PATH, json={"pinned": True, "note": "fixture-written"}, headers=token())
            body = await response.json()
    assert response.status == 409 and body["code"] == "dialog_state_unknown"
    assert "не подтверждено" in body["error"]
    assert MARKER not in str(body) and MARKER not in caplog.text
    assert fixture.updates == 1
    # The result actually committed: the error must not say it was unsaved.
    state = await vd.get_state(pool, OWNER, PEER)
    assert state["pinned"] is True and state["note"] == "fixture-written"


class MissingRowPool:
    """Fixture-only concurrent removal between the original INSERT and UPDATE."""
    def __init__(self, pool):
        self.pool = pool
        self.updates = 0

    async def execute(self, query, *args):
        result = await self.pool.execute(query, *args)
        if query.startswith("INSERT INTO vault_chat_state"):
            await self.pool.execute("DELETE FROM vault_chat_state WHERE owner_id=$1 AND chat_id=$2",
                                    OWNER, PEER)
        return result

    async def fetchrow(self, query, *args):
        if query.startswith("UPDATE vault_chat_state"):
            self.updates += 1
        return await self.pool.fetchrow(query, *args)


@pytest.mark.asyncio
async def test_actual_missing_update_row_never_confirms_purchase_or_layer(pool, monkeypatch):
    fixture = MissingRowPool(pool)
    layer = AsyncMock()
    monkeypatch.setattr(vd, "_purchase_to_layer", layer)
    async with signed_client(fixture, monkeypatch) as client:
        response = await client.post(PATH, json={"purchased": True}, headers=token())
        body = await response.json()
    assert response.status == 409 and body["code"] == "dialog_state_unknown"
    assert fixture.updates == 1
    layer.assert_not_awaited()
    assert await pool.fetchval("SELECT COUNT(*) FROM vault_chat_state WHERE owner_id=$1 AND chat_id=$2",
                               OWNER, PEER) == 0
