"""Vault replies: do not disclose provider errors or assert uncertain sends failed."""
from __future__ import annotations

import logging
from types import SimpleNamespace as N
from unittest.mock import AsyncMock

import aiogram
import pytest
from aiogram.exceptions import (
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramNetworkError,
    TelegramRetryAfter,
    TelegramServerError,
    TelegramUnauthorizedError,
)
from aiogram.methods import SendMessage
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from services import mini_app_api as api
from services import mini_app_vault, owner_sessions
from services import vault_service as vault
from services.mini_app_auth import make_token

OWNER = 7100700123
PEER = 7200700123
OTHER = 7300700123
CONN = "fixture-private-connection"
SIGN = "fixture-vault-reply-signature"
MARKER = "private-fixture-error-text"
PATH = f"/api/miniapp/vault/chat/{PEER}/reply"
METHOD = SendMessage(chat_id=PEER, text="fixture")


def token(uid=OWNER):
    return {"Authorization": "Bearer " + make_token(uid, SIGN, sid="fixture-reply")}


@pytest.fixture
def local_app(monkeypatch):
    monkeypatch.setattr(api, "_bot_token", lambda: SIGN)
    monkeypatch.setattr(api, "_is_admin", lambda uid: uid == OWNER)
    monkeypatch.setattr(owner_sessions, "_REVOKED", set())
    pool = N(fetch=AsyncMock(return_value=[{"connection_id": CONN, "can_reply": True}]),
             execute=AsyncMock(return_value="INSERT 0 1"))
    bot = N(send_message=AsyncMock(return_value=N(message_id=123, chat=N(id=PEER))),
            session=N(close=AsyncMock()))
    monkeypatch.setattr(aiogram, "Bot", lambda **_: bot)
    monkeypatch.setattr(vault, "encrypt_token", lambda _: "ENC:fixture-ciphertext")
    app = web.Application()
    mini_app_vault.setup_routes(app, pool)
    return app, pool, bot


def assert_private(body, caplog):
    assert MARKER not in str(body)
    for rec in caplog.records:
        if rec.name in ("services.mini_app_api", "services.vault_service"):
            assert not rec.exc_info
            assert all(secret not in rec.getMessage() for secret in (MARKER, str(OWNER), str(PEER), CONN))


@pytest.mark.asyncio
@pytest.mark.parametrize("value", [[], ["hi"], 1, True, "text", {"text": ["hi"]}, {"text": 123}, {"text": {"x": "y"}}])
async def test_invalid_json_never_dispatches(local_app, value):
    app, pool, bot = local_app
    async with TestClient(TestServer(app)) as client:
        # aiohttp json=None means no JSON body, so use explicit non-null forms.
        response = await client.post(PATH, json=value, headers=token())
        assert response.status == 400, await response.text()
        assert "error" in await response.json()
        pool.fetch.assert_not_awaited()
        bot.send_message.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure,status,code", [
    (TimeoutError(MARKER), 409, "reply_unknown"),
    (ConnectionError(MARKER), 409, "reply_unknown"),
    (RuntimeError(MARKER), 409, "reply_unknown"),
    (TelegramNetworkError(METHOD, MARKER), 409, "reply_unknown"),
    (TelegramServerError(METHOD, MARKER), 409, "reply_unknown"),
    (TelegramBadRequest(METHOD, MARKER), 400, "reply_rejected"),
    (TelegramForbiddenError(METHOD, MARKER), 403, "reply_forbidden"),
    (TelegramUnauthorizedError(METHOD, MARKER), 403, "reply_forbidden"),
    (TelegramRetryAfter(METHOD, MARKER, 30), 429, "reply_rate_limited"),
])
async def test_transport_receipt_is_truthful_without_private_error(local_app, caplog, failure, status, code):
    app, pool, bot = local_app
    bot.send_message.side_effect = failure
    with caplog.at_level(logging.INFO):
        async with TestClient(TestServer(app)) as client:
            result = await client.post(PATH, json={"text":"fixture"}, headers=token())
            body = await result.json()
    assert result.status == status
    assert body["code"] == code
    assert_private(body, caplog)
    if code == "reply_unknown":
        assert "не подтвержд" in body["error"].lower()
        assert "не повтор" in body["error"].lower()
    bot.send_message.assert_awaited_once_with(PEER, "fixture", business_connection_id=CONN)
    pool.execute.assert_not_awaited()
    bot.session.close.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("receipt", [None, N(message_id=None), N(message_id=0), N(message_id=True),
                                      N(message_id=7), N(message_id=7, chat=N(id=float(PEER))), N(message_id=7, chat=N(id=OTHER)), N(message_id=7,chat=N(id=PEER),business_connection_id="different")])
async def test_unverified_provider_success_is_unknown_not_archived(local_app, caplog, receipt):
    app, pool, bot = local_app
    bot.send_message.return_value = receipt
    async with TestClient(TestServer(app)) as client:
        result = await client.post(PATH, json={"text":"fixture"}, headers=token())
        body = await result.json()
    assert result.status == 409 and body["code"] == "reply_unknown"
    bot.send_message.assert_awaited_once()
    pool.execute.assert_not_awaited()
    assert_private(body, caplog)


@pytest.mark.asyncio
async def test_pre_dispatch_lookup_failure_does_not_claim_unknown_send(local_app, caplog):
    app, pool, bot = local_app
    pool.fetch.side_effect = RuntimeError(MARKER)
    with caplog.at_level(logging.INFO):
        async with TestClient(TestServer(app)) as client:
            result = await client.post(PATH, json={"text":"fixture"}, headers=token())
            body = await result.json()
    assert result.status == 503 and body["code"] == "reply_lookup_failed"
    assert "не отправлялся" in body["error"]
    bot.send_message.assert_not_awaited()
    assert_private(body, caplog)


@pytest.mark.asyncio
async def test_confirmed_send_with_local_echo_failure_is_not_failed_send(local_app, caplog):
    app, pool, bot = local_app
    pool.execute.side_effect = RuntimeError(MARKER)
    with caplog.at_level(logging.INFO):
        async with TestClient(TestServer(app)) as client:
            result = await client.post(PATH, json={"text":"fixture"}, headers=token())
            body = await result.json()
    assert result.status == 200 and body == {"ok": True, "message_id": 123, "archive_recorded": False}
    assert_private(body, caplog)
    bot.send_message.assert_awaited_once()
    pool.execute.assert_awaited_once()


@pytest.mark.asyncio
async def test_valid_receipt_and_owner_boundary_unchanged(local_app):
    app, pool, bot = local_app
    async with TestClient(TestServer(app)) as client:
        foreign = await client.post(PATH + f"?owner_id={OTHER}", json={"text":"fixture"}, headers=token())
        assert foreign.status == 403
        pool.fetch.assert_not_awaited()
        bot.send_message.assert_not_awaited()
        result = await client.post(PATH, json={"text":" fixture "}, headers=token())
        assert result.status == 200 and await result.json() == {"ok": True, "message_id": 123}
        bot.send_message.assert_awaited_once_with(PEER, "fixture", business_connection_id=CONN)
        pool.execute.assert_awaited_once()


@pytest.mark.asyncio
async def test_failed_bot_construction_is_before_dispatch(local_app, monkeypatch, caplog):
    app, pool, bot = local_app

    def fail(**_):
        raise RuntimeError(MARKER)

    monkeypatch.setattr(aiogram, "Bot", fail)
    with caplog.at_level(logging.INFO):
        async with TestClient(TestServer(app)) as client:
            result = await client.post(PATH, json={"text":"fixture"}, headers=token())
            body = await result.json()
    assert result.status == 503 and body["code"] == "reply_bot_unavailable"
    assert "не отправлялся" in body["error"]
    pool.fetch.assert_not_awaited()
    bot.send_message.assert_not_awaited()
    assert_private(body, caplog)


@pytest.mark.asyncio
@pytest.mark.parametrize("result_value", [None, {"ok": True}, {"ok": True, "message_id": False}, {"ok": "false", "message_id": 123}])
async def test_bad_internal_receipt_never_claims_success(local_app, monkeypatch, result_value):
    app, pool, bot = local_app
    sender = AsyncMock(return_value=result_value)
    monkeypatch.setattr(vault, "send_reply", sender)
    async with TestClient(TestServer(app)) as client:
        result = await client.post(PATH, json={"text":"fixture"}, headers=token())
        assert result.status == 409 and (await result.json())["code"] == "reply_unknown"
    sender.assert_awaited_once()
    bot.send_message.assert_not_awaited()
    pool.execute.assert_not_awaited()


@pytest.mark.asyncio
async def test_unexpected_internal_exception_after_call_is_unknown(local_app, monkeypatch, caplog):
    app, _, bot = local_app
    sender = AsyncMock(side_effect=RuntimeError(MARKER))
    monkeypatch.setattr(vault, "send_reply", sender)
    with caplog.at_level(logging.INFO):
        async with TestClient(TestServer(app)) as client:
            result = await client.post(PATH, json={"text":"fixture"}, headers=token())
            body = await result.json()
    assert result.status == 409 and body["code"] == "reply_unknown"
    assert_private(body, caplog)
    sender.assert_awaited_once()
    bot.session.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_archive_conflict_is_not_an_unverified_success(local_app):
    app, pool, bot = local_app
    pool.execute.return_value = "INSERT 0 0"
    async with TestClient(TestServer(app)) as client:
        result = await client.post(PATH, json={"text":"fixture"}, headers=token())
        assert result.status == 200 and await result.json() == {
            "ok": True, "message_id": 123, "archive_recorded": False}
    bot.send_message.assert_awaited_once()
