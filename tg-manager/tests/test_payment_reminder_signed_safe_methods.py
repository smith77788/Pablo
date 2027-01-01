"""Only explicit POST may cross the invoice-reminder delivery boundary.

Real signed authentication, sales router and unpaid-invoice read handler.
Synthetic rows; every persistence mark and delivery is an in-memory no-op.
The local test client is the only network connection.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import aiohttp
import pytest
import pytest_asyncio
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer, make_mocked_request

from database import db
from services import mini_app_api, mini_app_sales, owner_sessions, sales_orders
from services.mini_app_auth import make_token

_PATH = "/api/miniapp/sales/orders/payment_reminders"
_OWNER = 701
_OTHER = 702
_KEY = "1:synthetic-payment-method-guard-no-real-token"


def _auth(uid=_OWNER, **kwargs):
    return {"Authorization": "Bearer " + make_token(uid, _KEY, **kwargs)}


@pytest_asyncio.fixture
async def reminder_client(monkeypatch):
    calls = dict(read=0, peek=0, claim=0, transport=0, send=0, forget=0)
    order = dict(id=901, owner_id=_OWNER, status="new",
                 invoice_sent_at=datetime.now(timezone.utc)-timedelta(days=3))
    owners = []
    class Pool:
        async def fetch(self, sql, owner, _limit):
            assert "o.owner_id = $1" in sql
            calls["read"] += 1
            owners.append(owner)
            return [order] if owner == _OWNER else []

    async def peek(*args, **_kwargs):
        assert args[1:3] == (_OWNER, "pay_remind:901")
        calls["peek"] += 1
        return False

    async def claim(*args, **_kwargs):
        assert args[1:3] == (_OWNER, "pay_remind:901")
        calls["claim"] += 1
        return True

    async def send(*args, **_kwargs):
        assert isinstance(args[1], FakeTransport) and args[2] == order
        calls["send"] += 1
        return True

    async def forget(*args, **_kwargs):
        calls["forget"] += 1

    class FakeTransport:
        async def __aenter__(self):
            calls["transport"] += 1
            return self

        async def __aexit__(self, *_args):
            return False

    # Authentication remains production code, with an exclusively local key.
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: _KEY)
    monkeypatch.setattr(owner_sessions, "is_revoked", lambda sid: sid == "fixture-revoked")
    monkeypatch.setattr(db, "notify_dedup_peek", peek)
    monkeypatch.setattr(db, "notify_dedup_ok", claim)
    monkeypatch.setattr(db, "notify_dedup_forget", forget)
    monkeypatch.setattr(sales_orders, "remind_payment", send)

    app = web.Application()
    mini_app_sales.setup_routes(app, Pool())
    handler = next(r.handler for r in app.router.routes()
                   if r.method == "POST" and r.resource.canonical == _PATH)
    async with TestClient(TestServer(app, host="127.0.0.1")) as client:
        # TestClient already owns its real, loopback-only session. Trap the
        # handler's transport factory before any request can reach it.
        monkeypatch.setattr(aiohttp, "ClientSession", FakeTransport)
        yield client, calls, owners, handler


def _read_only(calls, *, reads=1, peeks=1):
    assert calls == dict(read=reads, peek=peeks, claim=0, transport=0, send=0, forget=0)


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["GET", "HEAD"])
async def test_signed_safe_methods_do_not_claim_or_dispatch(reminder_client, method):
    client, calls, owners, _handler = reminder_client
    response = await client.request(method, _PATH, headers=_auth())
    assert response.status == 200
    if method == "GET":
        assert await response.json() == dict(ok=True, waiting=1, protected_today=0, reminded_today=0,
                                             will_send=1, left=0)
    else:
        assert await response.read() == b""
    assert owners == [_OWNER]
    _read_only(calls)


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["GET", "HEAD", "POST"])
@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer invalid"}, _auth(sid="fixture-revoked")])
async def test_unauthorized_methods_do_not_touch_orders(reminder_client, method, headers):
    client, calls, owners, _handler = reminder_client
    response = await client.request(method, _PATH, headers=headers)
    assert response.status == 401
    assert not owners and not any(calls.values())


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["GET", "HEAD"])
async def test_other_signed_owner_has_no_due_rows(reminder_client, method):
    client, calls, owners, _handler = reminder_client
    response = await client.request(method, _PATH, headers=_auth(_OTHER))
    assert response.status == 200
    if method == "GET":
        assert (await response.json())["waiting"] == 0
    else:
        assert await response.read() == b""
    assert owners == [_OTHER]
    _read_only(calls, peeks=0)


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["OPTIONS", "PUT", "PATCH", "DELETE"])
async def test_unregistered_methods_have_no_side_effect(reminder_client, method):
    client, calls, owners, _handler = reminder_client
    response = await client.request(method, _PATH, headers=_auth())
    assert response.status == 405
    assert not owners and not any(calls.values())


@pytest.mark.asyncio
async def test_unrecognized_method_refused_by_handler_itself(reminder_client):
    _client, calls, owners, handler = reminder_client
    with pytest.raises(web.HTTPMethodNotAllowed):
        await handler(make_mocked_request("TRACE", _PATH, headers=_auth()))
    assert not owners and not any(calls.values())


@pytest.mark.asyncio
async def test_explicit_post_keeps_existing_synthetic_behavior(reminder_client):
    client, calls, owners, _handler = reminder_client
    response = await client.post(_PATH, headers=_auth(), json={})
    assert response.status == 200 and (await response.json())["sent"] == 1
    assert owners == [_OWNER]
    assert calls == dict(read=1, peek=1, claim=1, transport=1, send=1, forget=0)


@pytest.mark.asyncio
async def test_repeated_signed_previews_leave_no_marks(reminder_client):
    client, calls, owners, _handler = reminder_client
    for method in ("HEAD", "GET", "HEAD", "GET"):
        response = await client.request(method, _PATH, headers=_auth())
        assert response.status == 200
        await response.read()
    assert owners == [_OWNER]*4
    _read_only(calls, reads=4, peeks=4)
