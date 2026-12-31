"""Vault notification settings reject ambiguous input and never log private failures."""
from __future__ import annotations

import asyncio
import json
import logging
from unittest.mock import AsyncMock

import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from services import mini_app_api as api
from services import mini_app_vault
from services import vault_service as vault

OWNER = 7100160123
OTHER = 7200260123
MARKER = "synthetic-private-settings-exception"
PATH = "/api/miniapp/vault/settings"


async def request(monkeypatch, pool, method="GET", payload=None, *, uid=OWNER,
                  selected=None, admin=False):
    monkeypatch.setattr(api, "_get_uid", lambda _: uid)
    monkeypatch.setattr(api, "_is_admin", lambda u: admin and u == OWNER)
    app = web.Application()
    mini_app_vault.setup_routes(app, pool)
    args = {} if method != "POST" else {"data": json.dumps(payload),
                                        "headers": {"Content-Type": "application/json"}}
    async with TestClient(TestServer(app)) as client:
        path = PATH if selected is None else f"{PATH}?owner_id={selected}"
        result = await client.request(method, path, **args)
        data = await result.text()
        return result.status, result.content_type, data


def assert_safe_failure(result, caplog, operation, code, fragment):
    status, mime, data = result
    assert (status, mime) == (500, "application/json")
    body = json.loads(data)
    assert body["code"] == code and fragment in body["error"]
    assert MARKER not in data and MARKER not in caplog.text
    records = [r for r in caplog.records if operation in r.getMessage()]
    assert records and all(not r.exc_info for r in records)
    assert all(str(OWNER) not in r.getMessage() and str(OTHER) not in r.getMessage()
               for r in records)


@pytest.mark.parametrize("payload", [None, [], "false", 1,
                                     {"notify_deleted": "false"},
                                     {"notify_edited": 0},
                                     {"notify_deleted": True, "notify_edited": []}])
def test_invalid_notification_payload_never_writes(monkeypatch, payload):
    pool = type("Pool", (), {"execute": AsyncMock(), "fetchrow": AsyncMock(return_value=None)})()
    status, mime, _ = asyncio.run(request(monkeypatch, pool, "POST", payload))
    assert (status, mime) == (400, "application/json")
    pool.execute.assert_not_awaited()
    pool.fetchrow.assert_not_awaited()


@pytest.mark.parametrize("method,phase", [("GET", "read"), ("POST", "write"), ("POST", "read")])
@pytest.mark.parametrize("exception", [RuntimeError, asyncpg.ConnectionDoesNotExistError])
def test_settings_failure_is_private_and_never_claims_unsaved(monkeypatch, caplog,
                                                        method, phase, exception):
    pool = type("Pool", (), {"execute": AsyncMock(), "fetchrow": AsyncMock(return_value=None)})()
    (pool.execute if phase == "write" else pool.fetchrow).side_effect = exception(MARKER)
    with caplog.at_level(logging.INFO):
        result = asyncio.run(request(monkeypatch, pool, method, {"notify_deleted": False}))
    if method == "GET":
        pool.execute.assert_not_awaited()
        assert_safe_failure(result, caplog, "vault_settings_read", "settings_read_failed", "прочитать")
    else:
        pool.execute.assert_awaited_once()
        if phase == "write":
            pool.fetchrow.assert_not_awaited()
        else:
            pool.fetchrow.assert_awaited_once()
        assert_safe_failure(result, caplog, f"vault_settings_{phase}", "settings_write_unknown", "провер")
        assert "не сохранены" not in result[2]


@pytest.mark.parametrize("uid,selected,admin,expected", [(None,None,False,401),
    (OWNER,OTHER,False,403),(OWNER,OTHER,True,403)])
def test_settings_write_denial_precedes_any_storage(monkeypatch, uid, selected, admin, expected):
    pool = type("Pool", (), {"execute": AsyncMock(), "fetchrow": AsyncMock()})()
    status, _, _ = asyncio.run(request(monkeypatch, pool, "POST", {"notify_deleted": False},
                                      uid=uid, selected=selected, admin=admin))
    assert status == expected
    pool.execute.assert_not_awaited()
    pool.fetchrow.assert_not_awaited()


def test_valid_partial_settings_preserve_omitted_and_read_exact_owner(monkeypatch):
    stored = {"user_chat_id": OWNER, "notify_deleted": True, "notify_edited": True}
    pool = type("Pool", (), {"execute": AsyncMock(), "fetchrow": AsyncMock(return_value=stored)})()
    status, _, data = asyncio.run(request(monkeypatch, pool, "POST", {"notify_deleted": True,
                                                                     "notify_edited": None}))
    assert status == 200 and json.loads(data) == {"notify_deleted": True, "notify_edited": True}
    sql, *values = pool.execute.await_args.args
    assert "notify_deleted=$2" in sql and "notify_edited=" not in sql and values == [OWNER, True]
    assert pool.fetchrow.await_args.args[1:] == (OWNER, None)


def test_settings_head_never_writes(monkeypatch):
    pool = type("Pool", (), {"execute": AsyncMock(), "fetchrow": AsyncMock(return_value=None)})()
    status, _, _ = asyncio.run(request(monkeypatch, pool, "HEAD"))
    assert status == 200
    pool.execute.assert_not_awaited()
    pool.fetchrow.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("lost_ack", ["write", "readback"])
async def test_real_postgres_settings_write_unknown_reconciles_on_signed_read(
        monkeypatch, caplog, lost_ack):
    from services.mini_app_auth import make_token

    from tests.test_vault_ingest_revocation_postgres import _real_pool

    signing = "synthetic-vault-settings-signing"
    monkeypatch.setattr(api, "_bot_token", lambda: signing)
    monkeypatch.setattr(api, "_is_admin", lambda _: False)
    async with await _real_pool() as pool:
        class LostAck:
            writes = 0
            fail_read = False

            async def execute(self, sql, *args):
                self.writes += 1
                await pool.execute(sql, *args)
                if lost_ack == "write":
                    raise ConnectionError(MARKER)
                self.fail_read = True

            async def fetchrow(self, sql, *args):
                if self.fail_read:
                    self.fail_read = False
                    raise ConnectionError(MARKER)
                return await pool.fetchrow(sql, *args)

        try:
            await vault.upsert_connection(pool, "fixture-settings-owner", OWNER, OWNER, False, True, {})
            await vault.upsert_connection(pool, "fixture-settings-other", OTHER, OTHER, False, True, {})
            await vault.set_notify_prefs(pool, OWNER, False, False)
            await vault.set_notify_prefs(pool, OTHER, True, True)
            wrapped = LostAck()
            app = web.Application()
            mini_app_vault.setup_routes(app, wrapped)
            headers = {"Authorization": "Bearer " + make_token(OWNER, signing, sid="fixture-settings")}
            async with TestClient(TestServer(app)) as client:
                malformed = await client.post(PATH, headers=headers, json={"notify_deleted": "false"})
                assert malformed.status == 400 and wrapped.writes == 0
                forbidden = await client.post(f"{PATH}?owner_id={OTHER}", headers=headers,
                                              json={"notify_deleted": False})
                assert forbidden.status == 403 and wrapped.writes == 0
                with caplog.at_level(logging.INFO):
                    response = await client.post(PATH, headers=headers, json={"notify_deleted": True})
                    receipt = (response.status, response.content_type, await response.text())
                assert_safe_failure(receipt, caplog,
                                    "vault_settings_write" if lost_ack == "write" else "vault_settings_read",
                                    "settings_write_unknown", "провер")
                assert wrapped.writes == 1
                read = await client.get(PATH, headers=headers)
                assert read.status == 200
                assert await read.json() == {"notify_deleted": True, "notify_edited": False}
                assert wrapped.writes == 1
            other = await vault.get_notify_prefs(pool, OTHER)
            assert other["notify_deleted"] and other["notify_edited"]
        finally:
            await pool.execute("DELETE FROM business_connections WHERE owner_id=ANY($1::bigint[])",
                               [OWNER, OTHER])


@pytest.mark.parametrize("stored,payload,reason", [
    (None, {"notify_deleted": True}, "no_active_connection"),
    (None, {"notify_deleted": False}, "no_active_connection"),
    ({"user_chat_id": OWNER, "notify_deleted": False, "notify_edited": False},
     {"notify_deleted": True}, "mismatch"),
    ({"user_chat_id": OWNER, "notify_deleted": False, "notify_edited": True},
     {"notify_deleted": False, "notify_edited": False}, "mismatch"),
])
def test_unconfirmed_readback_never_returns_saved(monkeypatch, caplog, stored, payload, reason):
    pool = type("Pool", (), {"execute": AsyncMock(return_value="UPDATE 0"),
                             "fetchrow": AsyncMock(return_value=stored)})()
    with caplog.at_level(logging.INFO):
        status, mime, data = asyncio.run(request(monkeypatch, pool, "POST", payload))
    assert (status, mime) == (409, "application/json")
    assert json.loads(data)["code"] == "settings_write_unknown"
    assert "провер" in json.loads(data)["error"]
    assert f"vault_settings_readback reason={reason}" in caplog.text
    record = next(r for r in caplog.records if "vault_settings_readback" in r.getMessage())
    assert not record.exc_info and str(OWNER) not in record.getMessage()
    pool.execute.assert_awaited_once()
    pool.fetchrow.assert_awaited_once()


def test_noop_settings_post_is_read_only_even_when_disconnected(monkeypatch):
    pool = type("Pool", (), {"execute": AsyncMock(), "fetchrow": AsyncMock(return_value=None)})()
    status, _, data = asyncio.run(request(monkeypatch, pool, "POST", {"notify_deleted": None}))
    assert status == 200 and json.loads(data) == {"notify_deleted": False, "notify_edited": False}
    pool.execute.assert_not_awaited()
    pool.fetchrow.assert_awaited_once()


@pytest.mark.asyncio
async def test_real_postgres_readback_distinguishes_missing_and_nullable_chat(monkeypatch):
    from services.mini_app_auth import make_token

    from tests.test_vault_ingest_revocation_postgres import _real_pool

    signing = "synthetic-vault-settings-signing"
    monkeypatch.setattr(api, "_bot_token", lambda: signing)
    monkeypatch.setattr(api, "_is_admin", lambda _: False)
    async with await _real_pool() as pool:
        try:
            app = web.Application()
            mini_app_vault.setup_routes(app, pool)
            headers = {"Authorization": "Bearer " + make_token(OWNER, signing, sid="fixture-settings")}
            async with TestClient(TestServer(app)) as client:
                missing = await client.post(PATH, headers=headers, json={"notify_deleted": False})
                assert missing.status == 409 and (await missing.json())["code"] == "settings_write_unknown"
                await vault.upsert_connection(pool, "fixture-settings-owner", OWNER, None, False, True, {})
                active = await client.post(PATH, headers=headers, json={"notify_deleted": False})
                assert active.status == 200 and (await active.json())["notify_deleted"] is False
                prefs = await vault.get_notify_prefs(pool, OWNER)
                assert prefs["active_connection"] is True and prefs["user_chat_id"] is None
                await vault.upsert_connection(pool, "fixture-settings-owner", OWNER, None, False, False, {})
                disabled = await client.post(PATH, headers=headers, json={"notify_deleted": True})
                assert disabled.status == 409 and (await disabled.json())["code"] == "settings_write_unknown"
                assert not (await vault.get_notify_prefs(pool, OWNER))["active_connection"]
        finally:
            await pool.execute("DELETE FROM business_connections WHERE owner_id=$1", OWNER)
