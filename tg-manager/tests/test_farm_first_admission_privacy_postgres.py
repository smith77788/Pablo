"""A saved farm job remains verifiable when immediate queue admission is uncertain."""
import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from tests.isolated_migrated_pg import migrated_local_dsn  # noqa: F401


@pytest.mark.asyncio
@pytest.mark.parametrize("error_type", [TimeoutError, PermissionError, None])
async def test_saved_job_receipt_survives_first_admission_failure(
    monkeypatch, migrated_local_dsn, caplog, error_type,  # noqa: F811
):
    from services import mini_app_api, mini_app_farm, operation_bus
    from services.mini_app_auth import make_token

    uid, secret = 983421, "disposable-farm-admission-test-only"
    detail = "fixture-only queued payload and private provider details"
    monkeypatch.setenv("BOT_TOKEN", secret)
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: secret)
    calls = []

    async def submit(_pool, owner, kind, params, **kwargs):
        calls.append((owner, kind, params))
        if error_type:
            raise error_type(detail)
        return 761

    monkeypatch.setattr(operation_bus, "submit", submit)
    caplog.set_level("INFO", logger=mini_app_api.log.name)
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=2) as pool:
        account = await pool.fetchval(
            "INSERT INTO tg_accounts(owner_id,phone,session_str,is_active,username) "
            "VALUES($1,$2,'synthetic_session',true,'queue_receipt_account') RETURNING id",
            uid, "+79990003421",
        )
        app = web.Application()
        mini_app_farm.setup_routes(app, pool)
        auth = {"Authorization": "Bearer " + make_token(uid, secret)}
        async with TestClient(TestServer(app)) as http:
            async def post(path, data):
                response = await http.post("/api/miniapp/farm/jobs" + path, json=data, headers=auth)
                return response.status, await response.json()

            plan = {"kind": "channel", "count": 1, "account_ids": [account]}
            status, review = await post("/preview", plan)
            assert status == 200
            confirmation = review["confirmation"]
            body = {"plan": plan, "confirmation": confirmation}
            status, result = await post("", body)
            assert status == 200 and result["ok"] is True
            jid = result["job"]["id"]
            assert result["op_id"] == (None if error_type else 761)
            assert await post("/receipt", {"confirmation": confirmation}) == (
                200, {"ok": True, "state": "saved", "job_id": str(jid)},
            )
            assert await post("", body) == (
                200, {"ok": True, "job": {"id": jid}, "already_confirmed": True},
            )
            assert calls == [(uid, "farm_create", {"job_id": jid})]
            assert await pool.fetchval("SELECT count(*) FROM farm_create_jobs WHERE owner_id=$1", uid) == 1

    events = [r for r in caplog.records if r.name == mini_app_api.log.name and "farm:" in r.getMessage()]
    expected = {
        TimeoutError: [("ERROR", "farm: first admission outcome unknown for farm_create", None)],
        PermissionError: [("INFO", "farm: first admission refused for farm_create", None)],
        None: [],
    }
    assert detail not in caplog.text
    assert [(r.levelname, r.getMessage(), r.exc_info) for r in events] == expected[error_type]
