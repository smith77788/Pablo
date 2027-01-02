"""Read methods must never dispatch payment reminders or claim delivery marks.

Use the real aiohttp router and production setup_routes/handler. All business
inputs and delivery destinations are synthetic; no live database or HTTP
transport is used. The test guards only the method boundary.
"""
from __future__ import annotations

import importlib
import logging
import sys
from types import ModuleType

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from services import mini_app_sales

_PATH = "/api/miniapp/sales/orders/payment_reminders"
_OWNER = 701


def _module(monkeypatch, name, **attrs):
    return _register(monkeypatch, ModuleType(name), **attrs)


def _register(monkeypatch, mod, **attrs):
    name = mod.__name__
    mod.__dict__.update(attrs)
    monkeypatch.setitem(sys.modules, name, mod)
    parent, _, child = name.rpartition(".")
    if parent:
        monkeypatch.setattr(importlib.import_module(parent), child, mod, raising=False)
    return mod


@pytest.fixture
async def reminder_client(monkeypatch):
    from services.mini_app_api import _owner_ru

    calls = {"read": 0, "peek": 0, "claim": 0, "transport": 0, "send": 0, "forget": 0}

    class Pool:
        async def fetch(self, query, owner, _limit):
            assert "o.owner_id = $1" in query and owner == _OWNER
            calls["read"] += 1
            return [{"id": 901, "owner_id": _OWNER}]

    async def peek(*_args, fail_closed=False):
        assert fail_closed
        calls["peek"] += 1
        return False

    async def claim(*_args, fail_closed=False):
        assert fail_closed
        calls["claim"] += 1
        return True

    async def send(*_args):
        calls["send"] += 1
        return True

    async def forget(*_args):
        calls["forget"] += 1

    # Test only the sales route under its actual registration. Unrelated child
    # route modules and synthetic auth seam are intentionally stubbed.
    if "database" not in sys.modules:
        try:
            importlib.import_module("database")
        except ModuleNotFoundError:
            _module(monkeypatch, "database", __path__=[])
    _module(monkeypatch, "database.db", notify_dedup_peek=peek,
            notify_dedup_ok=claim, notify_dedup_forget=forget)
    _module(monkeypatch, "services.sales_orders", REMIND_EVERY_S=86400,
            payment_reminder_text=lambda _: "synthetic-only", remind_payment=send)
    for name in ("bot_sales_persona", "provider_marketplace", "owner_reason", "ai_gateway", "ai_quality"):
        _module(monkeypatch, f"services.{name}")
    for name in ("mini_app_sales_setup", "mini_app_shop_network", "mini_app_sales_home",
                 "mini_app_sales_network", "mini_app_sales_targets", "deal_mediator_http"):
        _module(monkeypatch, f"services.{name}", setup_routes=lambda *_: None)
    _module(monkeypatch, "services.security", validate_string=lambda x, *_a, **_kw: x)
    _register(monkeypatch, ModuleType("services.mini_app_api"),
            _err=lambda message, status=400: web.json_response({"error": message}, status=status),
            _get_uid=lambda req: _OWNER if req.headers.get("X-Synthetic-Owner") == "yes" else None,
            _is_admin=lambda _: False, _json_resp=web.json_response,
            _list_limit=None, _list_offset=None, _safe_fetchrow=None,
            _owner_ru=_owner_ru,
            int_field=None, log=logging.getLogger(__name__))

    class FakeTransport:
        async def __aenter__(self):
            calls["transport"] += 1
            return self

        async def __aexit__(self, *_args):
            return False

    app = web.Application()
    mini_app_sales.setup_routes(app, Pool())
    async with TestClient(TestServer(app)) as client:
        # TestClient already owns its real, local-only session; all subsequent
        # production transport construction is trapped by FakeTransport.
        monkeypatch.setattr(aiohttp, "ClientSession", FakeTransport)
        yield client, calls


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["GET", "HEAD"])
async def test_safe_methods_do_not_claim_or_dispatch(reminder_client, method):
    client, calls = reminder_client
    response = await client.request(method, _PATH, headers={"X-Synthetic-Owner": "yes"})
    assert response.status == 200
    if method == "GET":
        assert (await response.json())["will_send"] == 1
    else:
        assert await response.read() == b""
    assert calls == {"read": 1, "peek": 1, "claim": 0, "transport": 0, "send": 0, "forget": 0}


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["GET", "HEAD", "POST"])
async def test_unauthorized_methods_do_not_touch_orders(reminder_client, method):
    client, calls = reminder_client
    response = await client.request(method, _PATH)
    assert response.status == 401
    assert not any(calls.values())


@pytest.mark.asyncio
async def test_unregistered_method_has_no_side_effect(reminder_client):
    client, calls = reminder_client
    response = await client.request("OPTIONS", _PATH, headers={"X-Synthetic-Owner": "yes"})
    assert response.status == 405
    assert not any(calls.values())


@pytest.mark.asyncio
async def test_explicit_post_keeps_existing_synthetic_behavior(reminder_client):
    client, calls = reminder_client
    response = await client.post(_PATH, headers={"X-Synthetic-Owner": "yes"}, json={})
    assert response.status == 200 and (await response.json())["sent"] == 1
    assert calls == {"read": 1, "peek": 1, "claim": 1, "transport": 1, "send": 1, "forget": 0}


@pytest.mark.asyncio
async def test_repeated_previews_leave_no_delivery_marks(reminder_client):
    client, calls = reminder_client
    for method in ("HEAD", "GET", "HEAD", "GET"):
        response = await client.request(method, _PATH, headers={"X-Synthetic-Owner": "yes"})
        assert response.status == 200
        await response.read()
    assert calls == {"read": 4, "peek": 4, "claim": 0, "transport": 0, "send": 0, "forget": 0}
