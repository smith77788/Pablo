"""Route fixtures with signed synthetic owner tokens; no production app or DB."""
import asyncio
from unittest.mock import AsyncMock

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from services import crm_inbound_outbox, mini_app_api, mini_app_crm_inbound, owner_sessions
from services.mini_app_auth import make_token, make_url_ticket

_SECRET = "100000:synthetic-signing-key-only-for-aiohttp-fixture"
_PATH = mini_app_crm_inbound.PATH


def _auth(owner=71, sid="session-a"):
    return {"Authorization": "Bearer " + make_token(owner, _SECRET, sid=sid)}


def _exercise(monkeypatch, fn):
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: _SECRET)
    read = AsyncMock(return_value=crm_inbound_outbox.AlertSetting(False, False, "batched", False))
    write = AsyncMock(return_value=True)
    monkeypatch.setattr(crm_inbound_outbox, "get_setting", read)
    monkeypatch.setattr(crm_inbound_outbox, "set_enabled", write)
    pool = object()

    async def run():
        app = web.Application()
        get, post = mini_app_crm_inbound.make_handlers(pool)
        app.router.add_get(_PATH, get, allow_head=False)
        app.router.add_post(_PATH, post)
        async with TestClient(TestServer(app)) as client:
            await fn(client, read, write, pool)

    asyncio.run(run())


def test_requires_signed_bearer_and_ignores_url_auth(monkeypatch):
    monkeypatch.setattr(owner_sessions, "_REVOKED", {"ended-session"})

    async def scenario(client, read, write, pool):
        ticket = make_url_ticket(71, _SECRET, _PATH, sid="session-a")
        requested = [
            await client.get(_PATH),
            await client.get(_PATH, params={"ticket": ticket}),
            await client.get(_PATH, params={"token": make_token(71, _SECRET)}),
            await client.get(_PATH, headers={"Authorization": "Bearer invalid"},
                             params={"ticket": ticket}),
            await client.get(_PATH, headers=_auth(sid="ended-session")),
            await client.post(_PATH, json={"enabled": True}),
            await client.get(_PATH, headers=_auth(), params={"ticket": ticket}),
            await client.post(_PATH, headers=_auth(), params={"owner_id": "72"},
                              json={"enabled": True}),
        ]
        assert [r.status for r in requested] == [401, 401, 401, 401, 401, 401, 400, 400]
        read.assert_not_awaited()
        write.assert_not_awaited()

    _exercise(monkeypatch, scenario)


def test_owner_get_and_exact_boolean_post(monkeypatch):
    async def scenario(client, read, write, pool):
        response = await client.get(_PATH, headers=_auth(72))
        assert response.status == 200
        assert response.headers["Cache-Control"] == "no-store"
        assert await response.json() == {
            "ok": True, "enabled": False, "effective": False, "delivery_mode": "batched",
            "quiet_enabled": False,
        }
        read.assert_awaited_once_with(pool, owner_id=72, authenticated_actor_id=72)
        read.return_value = crm_inbound_outbox.AlertSetting(True, False, "digest", True)
        result = await client.post(_PATH, headers=_auth(71), json={"enabled": True})
        assert result.status == 200
        assert await result.json() == {
            "ok": True, "enabled": True, "effective": False, "delivery_mode": "digest",
            "quiet_enabled": True,
        }
        write.assert_awaited_once_with(pool, owner_id=71, authenticated_actor_id=71, enabled=True)

    _exercise(monkeypatch, scenario)


def test_payload_rejects_invalid_extra_duplicate_types_and_lengths(monkeypatch):
    async def scenario(client, read, write, pool):
        cases = [
            ("{}", 400), ('{"enabled":1}', 400), ('{"enabled":"true"}', 400),
            ('{"enabled":true,"owner_id":72}', 400), ('{"enabled":true,"enabled":false}', 400),
            ('["enabled",true]', 400), ("false", 400), ("{", 400), (" " * 257, 413),
        ]
        headers = _auth() | {"Content-Type": "application/json"}
        for payload, expected in cases:
            response = await client.post(_PATH, headers=headers, data=payload)
            assert response.status == expected, (payload, await response.text())
        wrong_type = await client.post(_PATH, headers=_auth(), data='{"enabled":true}')
        assert wrong_type.status == 415

        async def oversized_chunks():
            yield b" " * 129
            yield b" " * 129

        response = await client.post(_PATH, headers=headers, data=oversized_chunks())
        assert response.status == 413
        read.assert_not_awaited()
        write.assert_not_awaited()

    _exercise(monkeypatch, scenario)


def test_unavailable_prevents_enable_and_never_reports_guessed_success(monkeypatch):
    async def scenario(client, read, write, pool):
        unavailable = {"ok": False, "error": "settings_unavailable"}
        read.side_effect = OSError("fixture DB error")
        r = await client.get(_PATH, headers=_auth())
        assert r.status == 503 and await r.json() == unavailable
        r = await client.post(_PATH, headers=_auth(), json={"enabled": True})
        assert r.status == 503 and await r.json() == unavailable
        write.assert_not_awaited()

        # No pre-read is required for revocation; don't guess its state if the
        # verification read fails after the successful setter invocation.
        r = await client.post(_PATH, headers=_auth(), json={"enabled": False})
        assert r.status == 503 and await r.json() == unavailable
        write.assert_awaited_once_with(pool, owner_id=71, authenticated_actor_id=71, enabled=False)

        write.reset_mock()
        read.side_effect = [
            crm_inbound_outbox.AlertSetting(False, False, "batched", False),
            OSError("fixture readback error"),
        ]
        r = await client.post(_PATH, headers=_auth(), json={"enabled": True})
        assert r.status == 503 and await r.json() == unavailable
        write.assert_awaited_once()

    _exercise(monkeypatch, scenario)
