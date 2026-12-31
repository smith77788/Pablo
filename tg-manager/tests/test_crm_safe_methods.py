"""GET and implicit HEAD are read-only for the two CRM read/write routes.

Use actual route registration and request handling on loopback only. Synthetic
authority and stubs trap every settings write, delivery and external transport.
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

from services import crm_settings, crm_wish_notify, mini_app_uch

_SETTINGS = "/api/miniapp/uch/crm/settings"
_WISH = "/api/miniapp/uch/crm/wish-notify"
_OWNER = 701


def _stub(monkeypatch, name, **attrs):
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
async def crm_client(monkeypatch):
    calls = {"read_settings": 0, "write_settings": 0, "read_wishes": 0,
             "transport": 0, "send": 0}
    token = object()

    async def get_settings(pool, owner):
        assert pool is token and owner == _OWNER
        calls["read_settings"] += 1
        return {"reply_target_min": 15}

    async def write_settings(pool, owner, values):
        assert pool is token and owner == _OWNER
        calls["write_settings"] += 1
        return {"reply_target_min": values["reply_target_min"]}

    async def preview(pool, owner, item):
        assert pool is token and owner == _OWNER and item == "fixture"
        calls["read_wishes"] += 1
        return {"waiting": 1}

    async def send(pool, _http, owner, item, _text, _places):
        assert pool is token and owner == _OWNER and item == "fixture"
        calls["send"] += 1
        return {"sent": 1}

    async def holdout(*_args):
        return []

    async def currency(*_args):
        return "USD"

    _stub(monkeypatch, "services.contacts_hub", __path__=[])
    _stub(monkeypatch, "services.contacts_hub.segments", SEG_MAX=1, SEG_DM_CHUNK=1)
    _stub(monkeypatch, "services.contacts_hub.bulk_ops_engine",
          BulkContactReceiptMissing=type("BulkContactReceiptMissing", (Exception,), {}),
          BulkContactRequestConflict=type("BulkContactRequestConflict", (Exception,), {}))
    _stub(monkeypatch, "services.contacts_hub.repository", BadDate=ValueError)
    _stub(monkeypatch, "services.contacts_hub.crm_engine", _owner_currency=currency)
    monkeypatch.setattr(crm_settings, "get", get_settings)
    monkeypatch.setattr(crm_settings, "save", write_settings)
    _stub(monkeypatch, "services.crm_holdout", report=holdout, report_line=lambda value: value)
    monkeypatch.setattr(crm_wish_notify, "preview", preview)
    monkeypatch.setattr(crm_wish_notify, "send", send)
    _stub(monkeypatch, "services.owner_reason",
          response=lambda exc: web.json_response({"error": type(exc).__name__}, status=500))
    _stub(monkeypatch, "services.security", validate_integer=lambda x, **_kw: x,
          validate_string=lambda x, **_kw: x)
    helpers = dict.fromkeys(("_list_limit", "_safe_count", "_safe_fetch",
                            "_safe_fetchrow", "_safe_fetchval", "alive_accounts",
                            "read_upload", "read_upload_text", "int_field"))
    _register(monkeypatch, ModuleType("services.mini_app_api"), **helpers,
          _err=lambda msg, status=400: web.json_response({"error": msg}, status=status),
          _get_uid=lambda req: _OWNER if req.headers.get("X-Synthetic-Owner") == "yes" else None,
          _json_resp=web.json_response, UploadTooLarge=ValueError,
          _cached_user=lambda **_kwargs: lambda f: f,
          bad_body_response=lambda *_: None, log=logging.getLogger(__name__))

    class FakeTransport:
        async def __aenter__(self):
            calls["transport"] += 1
            return self

        async def __aexit__(self, *_a):
            return False

    app = web.Application()
    mini_app_uch.setup_routes(app, token)
    async with TestClient(TestServer(app)) as client:
        monkeypatch.setattr(aiohttp, "ClientSession", FakeTransport)
        yield client, calls


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["GET", "HEAD"])
@pytest.mark.parametrize("path,primary,payload", [
    (_SETTINGS, "read_settings", {"reply_target_min": 25}),
    (_WISH + "?item=fixture", "read_wishes", {"item": "fixture", "text": "synthetic-only"}),
])
async def test_read_methods_ignore_write_body(crm_client, method, path, primary, payload):
    client, calls = crm_client
    response = await client.request(method, path, headers={"X-Synthetic-Owner": "yes"}, json=payload)
    assert response.status == 200
    if method == "HEAD":
        assert await response.read() == b""
    else:
        await response.json()
    assert (calls["write_settings"], calls["transport"], calls["send"]) == (0, 0, 0)
    assert calls[primary] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("path", [_SETTINGS, _WISH + "?item=fixture"])
async def test_head_without_body_is_a_preview(crm_client, path):
    client, calls = crm_client
    response = await client.head(path, headers={"X-Synthetic-Owner": "yes"})
    assert response.status == 200 and await response.read() == b""
    assert calls["write_settings"] == calls["transport"] == calls["send"] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("path", [_SETTINGS, _WISH])
@pytest.mark.parametrize("method", ["HEAD", "GET", "POST"])
async def test_guest_cannot_read_or_write(crm_client, path, method):
    client, calls = crm_client
    response = await client.request(method, path)
    assert response.status == 401
    assert not any(calls.values())


@pytest.mark.asyncio
@pytest.mark.parametrize("path", [_SETTINGS, _WISH])
async def test_unregistered_methods_are_rejected(crm_client, path):
    client, calls = crm_client
    response = await client.request("OPTIONS", path, headers={"X-Synthetic-Owner": "yes"})
    assert response.status == 405 and not any(calls.values())


@pytest.mark.asyncio
async def test_explicit_post_keeps_existing_synthetic_behavior(crm_client):
    client, calls = crm_client
    headers = {"X-Synthetic-Owner": "yes"}
    res = await client.post(_SETTINGS, headers=headers, json={"reply_target_min": 25})
    assert res.status == 200 and (await res.json())["reply_target_min"] == 25
    res = await client.post(_WISH, headers=headers, json={"item": "fixture", "text": "synthetic-only"})
    assert res.status == 200 and (await res.json())["sent"] == 1
    assert calls == {"read_settings": 0, "write_settings": 1, "read_wishes": 0,
                     "transport": 1, "send": 1}
