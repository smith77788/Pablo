"""Multi-factory orders must never silently lose accounts from an approved roster."""
import os
from unittest.mock import AsyncMock

import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from services import mini_app_api, operation_bus
from services.factory_roster import parse_factory_roster

DSN = os.getenv("INFRAGRAM_TEST_DSN")


@pytest.mark.parametrize("value", [[], [True], [7, "7"], [2**63], ["+1"], "7", [1]*201])
def test_confirmation_rejects_ambiguous_ids(value):
    with pytest.raises(ValueError):
        parse_factory_roster(value)


@pytest.mark.asyncio
@pytest.mark.skipif(not DSN, reason="requires disposable PostgreSQL")
async def test_multi_factory_rejects_partial_or_changed_roster_and_preserves_exact_receipt(monkeypatch):
    owner, outsider = 6945339, 6945340
    exact_operation = 9007199254741007
    submit = AsyncMock(return_value=exact_operation)
    monkeypatch.setattr(operation_bus,"submit",submit)
    monkeypatch.setattr(mini_app_api,"_get_uid",lambda _r: owner)
    async with asyncpg.create_pool(DSN) as pool:
        async def add(uid, marker, active=True, status="active"):
            return await pool.fetchval(
                "INSERT INTO tg_accounts(owner_id,phone,session_str,is_active,acc_status) "
                "VALUES($1,$2,'fixture',$3,$4) RETURNING id",uid,marker,active,status)
        try:
            one = await add(owner,"fixture_one")
            two = await add(owner,"fixture_two")
            foreign = await add(outsider,"fixture_other")
            paused = await add(owner,"fixture_paused",False)
            banned = await add(owner,"fixture_banned",True,"banned")
            app=web.Application()
            mini_app_api.setup_routes(app,pool)
            async with TestClient(TestServer(app)) as client:
                cases=(
                    ("/api/miniapp/channels/bulk_create",{"title":"Personal group","channel_count":1,"is_group":True,"name_mode":"num"}),
                    ("/api/miniapp/bot_factory/create_new",{"name_template":"Personal bot","count":1,"name_mode":"num"}),
                )
                for endpoint, body in cases:
                    pending=submit.await_count
                    for invalid in ([],[one,one],[one,str(one)]):
                        assert (await client.post(endpoint,json={**body,"acc_id":one,"account_ids":invalid})).status==400
                    for stale in (foreign,paused,banned):
                        assert (await client.post(endpoint,json={**body,"account_ids":[one,stale]})).status==409
                    assert submit.await_count==pending
                    response=await client.post(endpoint,json={**body,"account_ids":[str(two),one]})
                    assert response.status==200,await response.text()
                    assert (await response.json())["operation_id"]==str(exact_operation)
                    assert submit.await_args.args[3]["account_ids"]==[two,one]
                    assert submit.await_count==pending+1
        finally:
            await pool.execute("DELETE FROM tg_accounts WHERE owner_id=ANY($1)",[owner,outsider])
