"""Vault media must cross session and owner checks even in the same HTTP cache."""
from __future__ import annotations

import asyncio
import os
import shutil
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from services import mini_app_api as api
from services import mini_app_vault, owner_sessions
from services import vault_service as vault
from services.mini_app_auth import make_token

OWNER, OTHER = 7100630, 7200630
SIGNING = "synthetic-vault-cache-signature"
SID = "fixture-vault-cache"
MEDIA = "/api/miniapp/vault/media/501/320?owner_id=7100630"


@pytest.fixture
def signed_app(monkeypatch, request):
    import aiogram

    monkeypatch.setattr(api, "_bot_token", lambda: SIGNING)
    monkeypatch.setattr(api, "_is_admin", lambda _: False)
    monkeypatch.setattr(owner_sessions, "_REVOKED", set())
    bot = SimpleNamespace(session=SimpleNamespace(close=AsyncMock()))
    monkeypatch.setattr(aiogram, "Bot", lambda **kwargs: bot)
    media = AsyncMock(return_value={"ok": True, "data": b"fixture-owner-private-media",
                                    "filename": "fixture.bin", "mime": "application/octet-stream"})
    monkeypatch.setattr(vault, "fetch_media", media)
    monkeypatch.setattr(vault, "export_data", AsyncMock(return_value={"exported": 0, "messages": []}))
    monkeypatch.setattr(vault, "get_notify_prefs", AsyncMock(return_value={
        "notify_deleted": False, "notify_edited": True}))
    app = web.Application()
    full = getattr(request, "param", "scoped") == "full"
    if full:
        from services.contacts_hub import legacy_crm
        monkeypatch.setattr(api, "apply_inline_migrations", AsyncMock())
        monkeypatch.setattr(legacy_crm, "run_backfill_once", AsyncMock())
        class Pool:
            async def fetch(self, *_):
                return []

            async def fetchrow(self, *_):
                return None

            async def fetchval(self, *_):
                return 0

            async def execute(self, *_):
                return "OK"

        api.setup_routes(app, Pool())
    else:
        mini_app_vault.setup_routes(app, object())

    async def page(_):
        return web.Response(text="<!doctype html><title>Local synthetic fixture</title>", content_type="text/html")

    async def revoke(_):
        owner_sessions._REVOKED.add(SID)
        return web.Response(status=204)

    async def clear(_):
        owner_sessions._REVOKED.discard(SID)
        return web.Response(status=204)

    async def legacy(request):
        if not api._get_uid(request):
            return web.Response(status=401)
        return web.Response(body=b"fixture-legacy", headers={"Cache-Control": "private, max-age=300"})

    app.router.add_get("/fixture-page", page)
    app.router.add_get("/fixture-legacy-media", legacy)
    app.router.add_post("/fixture-revoke", revoke)
    app.router.add_post("/fixture-clear", clear)
    return app, media, 403 if full else 401


def _token(uid=OWNER, sid=SID):
    return make_token(uid, SIGNING, sid=sid)


@pytest.mark.asyncio
@pytest.mark.parametrize("signed_app", ["scoped", "full"], indirect=True)
async def test_sensitive_vault_responses_disallow_cache(signed_app):
    app, media, revoked_status = signed_app
    async with TestClient(TestServer(app)) as client:
        headers = {"Authorization": "Bearer " + _token()}
        for path in (MEDIA, "/api/miniapp/vault/export?format=json", "/api/miniapp/vault/settings"):
            response = await client.get(path, headers=headers)
            assert response.status == 200
            assert "no-store" in response.headers.get("Cache-Control", ""), path
        miss = await client.get(MEDIA, headers={"Authorization": "Bearer " + _token(OTHER, "fixture-other")})
        assert miss.status == 403 and "no-store" in miss.headers.get("Cache-Control", "")
        owner_sessions._REVOKED.add(SID)
        revoked = await client.get(MEDIA, headers=headers)
        assert revoked.status == revoked_status and "no-store" in revoked.headers.get("Cache-Control", "")
        if revoked_status == 403:
            assert (await revoked.json())["code"] == "session_revoked"
        assert media.await_count == 1
        owner_sessions._REVOKED.clear()
        head = await client.head(MEDIA, headers=headers)
        assert head.status == 200 and head.headers["Cache-Control"] == "private, no-store"
        missing = await client.get("/api/miniapp/vault/fixture-missing", headers=headers)
        # The full router has a catch-all OPTIONS route, so an absent GET is 405.
        assert missing.status == (405 if revoked_status == 403 else 404)
        assert missing.headers["Cache-Control"] == "private, no-store"
        unsupported = await client.post(MEDIA, headers=headers, json={})
        assert unsupported.status == 405 and unsupported.headers["Cache-Control"] == "private, no-store"
        unrelated = await client.get("/fixture-legacy-media", headers={"Authorization": "Bearer " + _token(sid="fixture-new")})
        assert unrelated.headers["Cache-Control"] == "private, max-age=300"


@pytest.mark.asyncio
@pytest.mark.parametrize("signed_app", ["scoped", "full"], indirect=True)
async def test_real_chromium_cache_cannot_bypass_revoked_session(signed_app):
    if not shutil.which("node") or not os.getenv("CHROME_BIN"):
        pytest.skip("нужен локальный Chromium")
    app, media, revoked_status = signed_app
    async with TestServer(app) as server:
        proc = await asyncio.create_subprocess_exec(
            "node", "deploy/scripts/check_vault_http_cache.mjs", str(server.make_url("/")).rstrip("/"),
            _token(), _token(OTHER, "fixture-other"), str(revoked_status),
            cwd=Path(__file__).resolve().parents[1],
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=60)
        except TimeoutError:
            proc.kill()
            await proc.wait()
            raise
        assert proc.returncode == 0, stdout.decode() + stderr.decode()
        assert media.await_count == 2


def test_real_miniapp_attachment_and_export_bypass_legacy_cache():
    if not shutil.which("node") or not os.getenv("CHROME_BIN"):
        pytest.skip("нужен локальный Chromium")
    import subprocess

    result = subprocess.run(
        ["node", "deploy/scripts/check_vault_draft_isolation_dom.mjs"],
        cwd=Path(__file__).resolve().parents[1],
        env={**os.environ, "PYTHON": os.sys.executable},
        capture_output=True, text=True, timeout=120, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
