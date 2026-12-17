"""Delayed diagnostics from a synthetic owned bot use its current settings."""
import asyncio
import os
from urllib.parse import urlsplit

import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from services import bot_api, mini_app_api, mini_app_bots, owner_sessions
from services.mini_app_auth import make_token


@pytest.fixture()
def migrated_test_dsn():
    # Схему этой базы CI поднимает миграциями до тестов, как и для
    # остальных *_postgres тестов; без живой базы тест пропускается.
    dsn = os.getenv("INFRAGRAM_TEST_DSN", "")
    if not dsn:
        pytest.skip("нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")
    return dsn


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["none", "renamed", "paused", "rotated", "signed-session-ended", "refresh-unavailable"])
async def test_owned_diagnostics_explain_changed_bot_settings(monkeypatch, migrated_test_dsn, change):
    assert urlsplit(migrated_test_dsn).hostname in {"127.0.0.1", "::1", "localhost"}
    owner, bot = 2050061030, 880661030
    secret, sid = "1:offline-owner-fixture", "read-webhook-fixture"
    token = f"{bot}:synthetic-managed-webhook"
    path = f"/api/miniapp/bot/{bot}/webhook"
    auth = {"Authorization": "Bearer " + make_token(owner, secret, sid=sid)}
    entered, release = asyncio.Event(), asyncio.Event()
    calls = []

    async def fake_info(_session, observed):
        calls.append(observed)
        entered.set()
        await release.wait()
        return {"url": "", "pending_update_count": 7}

    monkeypatch.setattr(bot_api, "get_webhook_info", fake_info)
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: secret)
    monkeypatch.setattr(owner_sessions, "_REVOKED", set())
    async with asyncpg.create_pool(migrated_test_dsn, min_size=1, max_size=3) as pool:
        await pool.execute(
            "INSERT INTO managed_bots(token,bot_id,added_by,username) VALUES($1,$2,$3,'fixture')",
            token, bot, owner,
        )
        try:
            class Store:
                def __getattr__(self, name):
                    return getattr(pool, name)

                async def fetchrow(self, sql, *args, **kwargs):
                    if change == "refresh-unavailable" and entered.is_set():
                        raise asyncpg.PostgresConnectionError("fixture internal store error")
                    return await pool.fetchrow(sql, *args, **kwargs)

            app = web.Application()
            mini_app_bots.setup_routes(app, Store())
            async with TestClient(TestServer(app)) as client:
                pending = asyncio.ensure_future(client.get(path, headers=auth))
                try:
                    await asyncio.wait_for(entered.wait(), 2)
                    if change == "renamed":
                        await pool.execute("UPDATE managed_bots SET username='current_fixture' WHERE bot_id=$1", bot)
                    elif change == "paused":
                        await pool.execute("UPDATE managed_bots SET is_active=FALSE WHERE bot_id=$1", bot)
                    elif change == "rotated":
                        await pool.execute("UPDATE managed_bots SET token=$2 WHERE bot_id=$1", bot, token+"-new")
                    elif change == "signed-session-ended":
                        owner_sessions._REVOKED.add(sid)
                    release.set()
                    reply = await asyncio.wait_for(pending, 3)
                    data = await reply.json()
                    if change in {"none", "renamed"}:
                        assert reply.status == 200 and data["pending_update_count"] == 7
                        assert data["bot_username"] == ("current_fixture" if change == "renamed" else "fixture")
                    else:
                        expected = {"signed-session-ended": 401, "refresh-unavailable": 503}.get(change, 404)
                        assert reply.status == expected
                        assert not {"url", "pending_update_count", "bot_username"}.intersection(data)
                        assert "internal store error" not in str(data)
                    assert calls == [token]
                    assert "synthetic-managed-webhook" not in str(data)
                finally:
                    release.set()
                    await asyncio.gather(pending, return_exceptions=True)
        finally:
            await pool.execute("DELETE FROM managed_bots WHERE bot_id=$1", bot)
