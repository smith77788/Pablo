"""A lost Farm create response can be checked without replaying creation."""
import time
from types import SimpleNamespace
from uuid import uuid4

import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from tests.isolated_migrated_pg import migrated_local_dsn  # noqa: F401


@pytest.mark.asyncio
async def test_receipt_reads_committed_owner_job_on_read_only_connection(monkeypatch, migrated_local_dsn):
    from services import channel_change_approval as approvals, farm_job_review, mini_app_api, mini_app_farm
    from services import operation_bus
    from services.mini_app_auth import make_token

    uid, second = 983017, 983018
    secret = "disposable-receipt-fixture-only"
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: secret)
    monkeypatch.setenv("BOT_TOKEN", secret)

    async def no_action(*args, **kwargs):
        raise AssertionError("lookup must never run Telegram or the operation bus")

    monkeypatch.setattr(operation_bus, "submit", no_action)
    rid, missing = uuid4().hex, uuid4().hex
    now = int(time.time())
    monkeypatch.setattr(farm_job_review, "time", SimpleNamespace(time=lambda: now))

    def sign(review_id, **override):
        return approvals._sign({
            "purpose": farm_job_review._PURPOSE, "owner": uid, "review_id": review_id,
            "expires": now + 240, **override,
        })

    def payload(token):
        return {"confirmation": token}

    signed = sign(rid)
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=3) as writer, \
        asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=2,
                            server_settings={"default_transaction_read_only": "on"}) as reader:
        assert await reader.fetchval("SHOW transaction_read_only") == "on"
        app = web.Application()
        mini_app_farm.setup_routes(app, reader)
        async with TestClient(TestServer(app)) as client:
            async def post(body, *, owner=uid, path="/receipt"):
                headers = {"Authorization": "Bearer " + make_token(owner, secret)} if owner else {}
                async with client.post("/api/miniapp/farm/jobs" + path, json=body, headers=headers) as resp:
                    body = await resp.json() if resp.content_type == "application/json" else {}
                    return resp.status, resp.headers.get("Cache-Control"), body

            assert (await post(payload(signed), owner=0))[:2] == (401, "private, no-store")
            for body, actor in [
                (payload(signed), second), (payload(sign(rid, owner=True)), uid),
                (payload(sign(rid, purpose="other")), uid), (payload(sign(rid, expires=now - 901)), uid),
                (payload(sign(rid, expires="later")), uid), (payload(sign("G" + rid[1:])), uid),
                (payload(signed + "x"), uid), (payload("x" * 2049), uid), ({}, uid), ([], uid),
            ]:
                code, cache, error = await post(body, owner=actor)
                assert (code, cache) == (400, "private, no-store")
                assert signed not in str(error)

            unknown = (200, "private, no-store", {"ok": True, "state": "unknown"})
            assert await post(payload(signed)) == unknown
            async with writer.acquire() as conn:
                async with conn.transaction():
                    jid = 2**53 + 19
                    await conn.execute(
                        "INSERT INTO farm_create_jobs(id,owner_id,kind,requested,review_id) "
                        "VALUES($1,$2,'channel',1,$3)", jid, uid, rid,
                    )
                    assert await post(payload(signed)) == unknown
            await writer.execute(
                "INSERT INTO farm_create_jobs(id,owner_id,kind,requested) "
                "SELECT $1::bigint+g,$2,'channel',1 FROM generate_series(1,55) AS g", jid, uid,
            )
            await writer.execute(
                "INSERT INTO farm_create_jobs(owner_id,kind,requested,review_id) VALUES($1,'channel',1,$2)",
                second, missing,
            )
            assert await post(payload(sign(missing))) == unknown
            saved = (200, "private, no-store", {"ok": True, "state": "saved", "job_id": str(jid)})
            assert await post(payload(signed)) == saved
            recently_expired = sign(rid, expires=now - 1)
            assert await post(payload(recently_expired)) == saved
            assert await post(payload(sign(rid, expires=now - 900))) == saved
            code, _, _ = await post({**payload(recently_expired), "plan": {}}, path="")
            assert code == 409
            assert await writer.fetchval("SELECT count(*) FROM farm_create_jobs") == 57


@pytest.mark.asyncio
async def test_full_app_preserves_write_freshness_and_does_not_leak_lookup_error(
    monkeypatch, migrated_local_dsn, caplog,
):
    from services import channel_change_approval as approvals, farm_job_review, mini_app_api
    from services.mini_app_auth import make_token

    uid, secret = 983019, "disposable-freshness-fixture-only"
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: secret)
    monkeypatch.setenv("BOT_TOKEN", secret)
    monkeypatch.setenv("INFRAGRAM_PROJECT_PILOT_IDS", str(uid))
    now = int(time.time())
    signed = approvals._sign({
        "purpose": farm_job_review._PURPOSE, "owner": uid, "review_id": uuid4().hex, "expires": now + 240,
    })
    stale_auth = {"Authorization": "Bearer " + make_token(uid, secret, write_until=now - 1)}
    auth = {"Authorization": "Bearer " + make_token(uid, secret, write_until=now + 240)}
    path = "/api/miniapp/farm/jobs/receipt"
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=2,
                                   server_settings={"default_transaction_read_only": "on"}) as reader:
        calls = []
        real_lookup = farm_job_review.lookup_receipt

        async def track(pool, owner, data):
            calls.append(owner)
            return await real_lookup(pool, owner, data)

        monkeypatch.setattr(farm_job_review, "lookup_receipt", track)
        app = web.Application()
        mini_app_api.setup_routes(app, reader)
        app.on_startup.clear()
        async with TestClient(TestServer(app)) as client:
            assert (await client.post(path, json={"confirmation": signed})).status == 401
            res = await client.post(path, json={"confirmation": signed}, headers=stale_auth)
            assert res.status == 401 and (await res.json())["code"] == "init_data_stale"
            assert (await client.post(path, json=[], headers=auth)).status == 400
            assert not calls
            res = await client.post(path, json={"confirmation": signed}, headers=auth)
            assert res.status == 200 and res.headers["Cache-Control"] == "private, no-store"
            assert await res.json() == {"ok": True, "state": "unknown"}
            assert calls == [uid]

    class Unavailable:
        async def fetchval(self, *args, **kwargs):
            raise TimeoutError("synthetic private path in DB error")

    from services import mini_app_farm
    app = web.Application()
    mini_app_farm.setup_routes(app, Unavailable())
    caplog.clear()
    async with TestClient(TestServer(app)) as client:
        res = await client.post(path, json={"confirmation": signed}, headers=auth)
        assert res.status == 503 and res.headers["Cache-Control"] == "private, no-store"
        body = await res.json()
        assert "Результат неизвестен" in body["error"]
        assert signed not in str(body) and "synthetic private path" not in str(body)
        assert "job_id" not in body

    events = [rec for rec in caplog.records if rec.name == mini_app_api.log.name]
    assert [(rec.levelname, rec.getMessage(), rec.exc_info) for rec in events] == [
        ("WARNING", "farm job receipt: storage lookup unavailable", None),
    ]
    assert signed not in caplog.text
    assert "synthetic private path" not in caplog.text
    assert str(uid) not in caplog.text
