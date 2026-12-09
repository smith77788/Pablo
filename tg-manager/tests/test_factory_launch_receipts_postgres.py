"""HTTP and PostgreSQL confirmation tests; no Telegram worker is started."""
import asyncio
import os
from uuid import uuid4

import asyncpg
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
import pytest

from bot.utils import subscription
from services import mini_app_api, trial

DSN = os.getenv("INFRAGRAM_TEST_DSN")


@pytest.mark.asyncio
@pytest.mark.skipif(not DSN, reason="requires disposable PostgreSQL")
async def test_factory_receipt_survives_lost_response_terminal_status_and_history_cleanup(monkeypatch):
    owner, other = 60861519, 60861520

    async def no_trial(*_):
        return None

    async def no_plan(*_):
        return False

    monkeypatch.setattr(subscription, "require_plan", no_plan)
    monkeypatch.setattr(trial, "maybe_grant", no_trial)
    monkeypatch.setenv("QUOTA_FREE_OPS_MONTH", "2")
    monkeypatch.setattr(mini_app_api, "_get_uid", lambda request: int(request.headers.get("X-Owner", owner)))
    async with asyncpg.create_pool(DSN, min_size=1, max_size=6) as pool:
        for uid in (owner, other):
            await pool.execute("INSERT INTO platform_users(user_id) VALUES($1)",uid)
        acc = await pool.fetchval(
            """INSERT INTO tg_accounts(owner_id,phone,session_str,is_active,acc_status)
               VALUES($1,'fixture_factory_receipt','fixture',TRUE,'active') RETURNING id""",owner)
        app = web.Application()
        mini_app_api.setup_routes(app,pool)
        cases = [
            ("/api/miniapp/channels/bulk_create", {"title":"My Group", "is_group":True, "channel_count":1}),
            ("/api/miniapp/bot_factory/create_new", {"name_template":"My Bot", "count":1, "name_mode":"num"}),
        ]
        try:
            async with TestClient(TestServer(app)) as client:
                for endpoint, body in cases:
                    key = str(uuid4())
                    payload = {**body, "account_ids":[acc], "request_id":key}
                    # Polling for an unaccepted request must not ever queue it.
                    receipt = {"request_id":key, "receipt_only":True}
                    assert (await client.post(endpoint,json=receipt)).status == 404

                    # The first call's response may be lost. Observe results of
                    # simultaneous retries including reuse of the last free unit.
                    results = await asyncio.gather(*(client.post(endpoint,json=payload) for _ in range(10)))
                    for response in results:
                        assert response.status == 200, await response.text()
                    ids = {(await response.json())["operation_id"] for response in results}
                    assert len(ids) == 1
                    op_id = int(ids.pop())
                    other_key = str(uuid4())
                    same_batch = await client.post(endpoint,json={**payload,"request_id":other_key})
                    assert same_batch.status == 200 and (await same_batch.json())["operation_id"] == str(op_id)
                    other_receipt = await client.post(endpoint,json={"request_id":other_key,"receipt_only":True})
                    assert (await other_receipt.json())["operation_id"] == str(op_id)
                    await pool.execute(
                        "UPDATE operation_queue SET status='failed', created_at=now()-interval '4 hours' WHERE id=$1",op_id)
                    assert (await client.post(endpoint,json=receipt,headers={"X-Owner":str(other)})).status == 404
                    assert (await client.post(endpoint,json={**payload,"rogue_change":True})).status == 409
                    alternate = next(path for path, _ in cases if path != endpoint)
                    assert (await client.post(alternate,json=receipt)).status == 409

                    # The receipt survives a later change in executor health.
                    await pool.execute("UPDATE tg_accounts SET is_active=FALSE WHERE id=$1",acc)
                    replay = await (await client.post(endpoint,json=payload)).json()
                    assert replay["replayed"] is True and replay["operation_id"] == str(op_id)
                    await pool.execute("UPDATE tg_accounts SET is_active=TRUE WHERE id=$1",acc)

                    # Closing after acceptance only opens that operation. It
                    # never cancels or retries a Telegram write.
                    old = await (await client.post(endpoint,json={"request_id":key,"abandon_request":True})).json()
                    assert old["operation_id"] == str(op_id)
                    await pool.execute("DELETE FROM operation_queue WHERE id=$1",op_id)
                    gone = await (await client.post(endpoint,json=payload)).json()
                    assert gone["removed"] and gone["operation_id"] is None

                    abandoned_key = str(uuid4())
                    close = await client.post(endpoint,json={"request_id":abandoned_key,"abandon_request":True})
                    assert (await close.json())["abandoned"] is True
                    delayed = await client.post(endpoint,json={**payload,"request_id":abandoned_key})
                    assert (await delayed.json())["abandoned"] is True
                    assert not await pool.fetchval("SELECT COUNT(*) FROM operation_queue WHERE owner_id=$1",owner)
                assert await pool.fetchval("SELECT used FROM free_op_usage WHERE owner_id=$1",owner) == 2
        finally:
            await pool.execute("DELETE FROM operation_queue WHERE owner_id=$1",owner)
            await pool.execute("DELETE FROM free_op_usage WHERE owner_id=$1",owner)
            await pool.execute("DELETE FROM tg_accounts WHERE id=$1",acc)
            await pool.execute("DELETE FROM platform_users WHERE user_id=ANY($1::bigint[])",[owner,other])
