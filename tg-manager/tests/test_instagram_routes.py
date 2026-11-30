"""Реальные HTTP-маршруты Instagram: авторизация, изоляция и подпись событий."""
from __future__ import annotations

import hashlib
import hmac
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from services import mini_app_instagram as routes


@pytest.fixture
async def client(monkeypatch):
    from services import instagram as ig
    from services import mini_app_api as api

    monkeypatch.setattr(api, "_get_uid", lambda r: 42 if r.headers.get("Authorization") == "test" else None)
    app = web.Application()
    routes.setup_routes(app, object())
    async with TestClient(TestServer(app)) as http:
        yield http, ig


@pytest.mark.asyncio
async def test_all_private_routes_require_login(client):
    http, _ = client
    for method, path in (("get", "accounts"), ("post", "accounts"),
                         ("get", "threads"), ("get", "messages"),
                         ("post", "read"), ("post", "contact"),
                         ("post", "disconnect"), ("post", "reply"),
                         ("post", "campaign_preview"), ("post", "campaign")):
        response = await getattr(http, method)("/api/miniapp/instagram/" + path)
        assert response.status == 401, path


@pytest.mark.asyncio
async def test_caller_cannot_supply_owner(client, monkeypatch):
    http, ig = client
    call = AsyncMock(return_value={"id": 5, "status": "sent"})
    monkeypatch.setattr(ig, "send_reply", call)
    response = await http.post("/api/miniapp/instagram/reply", headers={"Authorization": "test"},
                               json={"thread_id": 7, "owner_id": 999, "text": "Ответ", "request_id": "intent-123"})
    assert response.status == 200
    assert call.call_args.args[1:] == (42, 7, "Ответ", "intent-123")


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [[], None, "x", 123])
async def test_bad_body_is_a_controlled_error(client, body):
    http, _ = client
    response = await http.post("/api/miniapp/instagram/contact",
                               headers={"Authorization": "test", "Content-Type": "application/json"},
                               data=json.dumps(body))
    assert response.status == 400
    assert (await response.json())["error"]


@pytest.mark.asyncio
@pytest.mark.parametrize("number", [True, 0, -1, "1.5", "١", 2**63, None])
async def test_invalid_thread_id_does_not_reach_storage(client, number, monkeypatch):
    http, ig = client
    call = AsyncMock()
    monkeypatch.setattr(ig, "mark_read", call)
    response = await http.post("/api/miniapp/instagram/read", headers={"Authorization": "test"},
                               json={"thread_id": number})
    assert response.status == 400
    call.assert_not_called()


@pytest.mark.asyncio
async def test_webhook_verification_requires_configured_secret(client, monkeypatch):
    http, _ = client
    query = "?hub.mode=subscribe&hub.verify_token=secret&hub.challenge=1234"
    monkeypatch.delenv("INSTAGRAM_VERIFY_TOKEN", raising=False)
    assert (await http.get("/webhooks/instagram" + query)).status == 403
    monkeypatch.setenv("INSTAGRAM_VERIFY_TOKEN", "secret")
    response = await http.get("/webhooks/instagram" + query)
    assert response.status == 200
    assert await response.text() == "1234"


@pytest.mark.asyncio
async def test_webhook_authenticates_raw_body_before_storage(client, monkeypatch):
    http, ig = client
    monkeypatch.setenv("INSTAGRAM_APP_SECRET", "test-app-secret")
    call = AsyncMock(return_value=1)
    monkeypatch.setattr(ig, "ingest_webhook", call)
    body = b'{"object":"instagram","entry":[]}'
    assert (await http.post("/webhooks/instagram", data=body)).status == 403
    call.assert_not_called()
    signature = "sha256=" + hmac.new(b"test-app-secret", body, hashlib.sha256).hexdigest()
    response = await http.post("/webhooks/instagram", data=body,
                               headers={"X-Hub-Signature-256": signature})
    assert response.status == 200
    assert await response.json() == {"ok": True, "recorded": 1}
    call.assert_awaited_once()
    assert (await http.post("/webhooks/instagram", data=body + b" ",
                           headers={"X-Hub-Signature-256": signature})).status == 403


@pytest.mark.asyncio
async def test_webhook_storage_failure_requests_redelivery_without_leaking(client, monkeypatch):
    http, ig = client
    monkeypatch.setattr(ig, "verify_signature", lambda *_: True)
    monkeypatch.setattr(ig, "ingest_webhook", AsyncMock(side_effect=RuntimeError("secret-token")))
    response = await http.post("/webhooks/instagram", json={"object": "instagram", "entry": []})
    assert response.status == 503
    assert "secret-token" not in await response.text()


@pytest.mark.asyncio
async def test_unexpected_api_error_never_exposes_token(client, monkeypatch):
    http, ig = client
    monkeypatch.setattr(ig, "connect_account", AsyncMock(side_effect=RuntimeError("secret-token")))
    response = await http.post("/api/miniapp/instagram/accounts", headers={"Authorization": "test"},
                               json={"kind": "professional", "token": "secret-token"})
    assert response.status == 500
    assert "secret-token" not in await response.text()


@pytest.mark.asyncio
async def test_message_page_passes_cursor_and_scopes_totals(monkeypatch):
    from services import instagram as ig
    from services import mini_app_api as api

    monkeypatch.setattr(api, "_get_uid", lambda _: 42)
    monkeypatch.setattr(ig, "get_thread", AsyncMock(return_value={"id": 7}))
    messages = AsyncMock(return_value=[{"id": 10, "text": "Старая страница"}])
    monkeypatch.setattr(ig, "list_messages", messages)
    pool = SimpleNamespace(fetchval=AsyncMock(side_effect=[205, True]))
    app = web.Application()
    routes.setup_routes(app, pool)
    async with TestClient(TestServer(app)) as http:
        response = await http.get("/api/miniapp/instagram/messages?thread_id=7&before_id=11")
        assert response.status == 200
        data = await response.json()
        assert data["total"] == 205 and data["next_before_id"] == 10
        messages.assert_awaited_once_with(pool, 42, 7, limit=200, before_id=11)
        assert pool.fetchval.call_args_list[0].args[1:] == (42, 7)
        assert pool.fetchval.call_args_list[1].args[1:] == (42, 7, 10)


@pytest.mark.asyncio
async def test_thread_list_forwards_filters_and_paging_before_the_query(client, monkeypatch):
    from services import instagram_crm
    http, ig = client
    monkeypatch.setattr(ig, 'list_threads', AsyncMock(return_value=[]))
    listing = AsyncMock(return_value={'threads': [{'id': 101, 'unread': 1}], 'total': 5, 'next_offset': 102})
    monkeypatch.setattr(instagram_crm, 'list_contacts', listing)
    response = await http.get('/api/miniapp/instagram/threads?unread=true&account_id=7&offset=100&limit=2&owner_id=999',
                              headers={'Authorization': 'test'})
    assert response.status == 200
    assert (await response.json())['total'] == 5
    listing.assert_awaited_once_with(listing.call_args.args[0], 42, offset=100, limit=2,
                                    account_id='7', unread=True)
