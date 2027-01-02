"""Owner-scoped identity receipt through the registered CRM GET and real PostgreSQL."""
from __future__ import annotations

import asyncio
import os
from uuid import uuid4

import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")


@pytest.mark.skipif(not DSN, reason="requires isolated PostgreSQL")
def test_identity_receipt_owner_scope_and_actual_query_failure(monkeypatch):
    from services import (campaign_origin, client_access_log, contact_opt_out,
                          customer_orders, mini_app_api, mini_app_crm, peer_night)

    owner_a, owner_b, owner_c, peer = 9927401, 9927402, 9927403, 9927404
    contact_a, contact_b = uuid4(), uuid4()
    owner = owner_a
    views = []

    async def record(_pool, **kw):
        views.append(kw)
        return True

    async def none(*_a, **_kw):
        return None

    async def false(*_a, **_kw):
        return False

    async def empty(*_a, **_kw):
        return {}

    monkeypatch.setattr(mini_app_api, "_get_uid", lambda _request: owner)
    monkeypatch.setattr(client_access_log, "record", record)
    monkeypatch.setattr(campaign_origin, "for_peer", none)
    monkeypatch.setattr(contact_opt_out, "is_opted_out", false)
    monkeypatch.setattr(customer_orders, "for_peer", none)
    monkeypatch.setattr(peer_night, "night_for", empty)

    async def run():
        nonlocal owner
        conn = await asyncpg.connect(DSN)
        tx = conn.transaction()
        await tx.start()
        try:
            for uid, cid in ((owner_a, contact_a), (owner_b, contact_b)):
                await conn.execute(
                    "INSERT INTO unified_contacts(id, owner_id, telegram_user_id, first_name) "
                    "VALUES($1,$2,$3,'Synthetic')", cid, uid, peer)
            app = web.Application()
            mini_app_crm.setup_routes(app, conn)
            async with TestClient(TestServer(app)) as client:
                for owner, expected in ((owner_a, str(contact_a)),
                                        (owner_b, str(contact_b)), (owner_c, None)):
                    response = await client.get(f"/api/miniapp/inbox/{peer}")
                    payload = await response.json()
                    assert response.status == 200
                    assert payload["contact_id"] == expected
                assert [v["owner_id"] for v in views] == [owner_a, owner_b, owner_c]
                # A session-local temporary table shadows only the contact identity
                # query. No durable schema change and no real data are involved.
                await conn.execute("CREATE TEMP TABLE unified_contacts (owner_id bigint, "
                                   "telegram_user_id bigint) ON COMMIT DROP")
                owner = owner_a
                response = await client.get(f"/api/miniapp/inbox/{peer}")
                payload = await response.json()
                assert response.status == 503 and payload["code"] == "timeout"
                assert len(views) == 3
        finally:
            await tx.rollback()
            await conn.close()

    asyncio.run(run())
