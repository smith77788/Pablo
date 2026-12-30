"""Read-only Vault errors must not copy private archive data into diagnostics."""
from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock

import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from services import mini_app_api as api
from services import mini_app_vault, vault_analytics, vault_dialogs
from services import vault_service as vault

OWNER = 7100199123
OTHER = 7200299123
CHAT = 7300399123
MSG = 7400499123
MARKER = "synthetic-private-archive-content"


class FailingCursor:
    @asynccontextmanager
    async def acquire(self):
        yield self

    @asynccontextmanager
    async def transaction(self, *, isolation, readonly):
        assert (isolation, readonly) == ("repeatable_read", True)
        yield

    async def fetchval(self, query, owner):
        assert owner == OWNER
        return 1

    async def cursor(self, query, owner, limit, *, prefetch):
        assert owner == OWNER
        raise RuntimeError(MARKER)
        yield  # pragma: no cover


async def request(monkeypatch, pool, path, *, admin=False):
    monkeypatch.setattr(api, "_get_uid", lambda _: OWNER)
    monkeypatch.setattr(api, "_is_admin", lambda uid: admin and uid == OWNER)
    app = web.Application()
    mini_app_vault.setup_routes(app, pool)
    async with TestClient(TestServer(app)) as client:
        result = await client.get("/api/miniapp/vault/" + path)
        return result.status, await result.json()


def assert_private_logs(caplog, operation, reason="error"):
    records = [r for r in caplog.records if r.name in (
        "services.mini_app_api", "services.vault_service")]
    relevant = [r for r in records if operation in r.getMessage()]
    assert relevant, "failure must remain observable"
    for record in relevant:
        assert reason in record.getMessage()
        assert not record.exc_info
        for private in (MARKER, str(OWNER), str(OTHER), str(CHAT), str(MSG)):
            assert private not in record.getMessage()
    assert MARKER not in caplog.text


@pytest.mark.parametrize("path,module,method,operation,fallback", [
    (f"chat/{CHAT}/messages", vault, "list_messages", "vault_messages",
     "Не удалось прочитать сообщения диалога."),
    ("recent", vault, "recent_activity", "vault_recent",
     "Не удалось прочитать последние сообщения хранилища."),
    ("export", vault, "export_data", "vault_export",
     "Не удалось выгрузить переписку."),
    ("dialogs", vault_dialogs, "dialogs", "vault_dialogs",
     "Не удалось прочитать список диалогов."),
    (f"chat/{CHAT}/info", vault_dialogs, "dialog_info", "vault_dialog_info",
     "Не удалось прочитать карточку диалога."),
])
def test_read_failure_keeps_response_without_private_diagnostics(
        monkeypatch, caplog, path, module, method, operation, fallback):
    failure = AsyncMock(side_effect=RuntimeError(MARKER))
    monkeypatch.setattr(module, method, failure)
    with caplog.at_level(logging.INFO):
        status, body = asyncio.run(request(monkeypatch, object(), path))
    assert status == 500 and body == {"error": fallback, "code": "error"}
    assert failure.await_args.args[1] == OWNER
    assert_private_logs(caplog, operation)


def test_real_readonly_search_cursor_failure(monkeypatch, caplog):
    with caplog.at_level(logging.INFO):
        status, body = asyncio.run(request(monkeypatch, FailingCursor(), "search?q=hi"))
    assert status == 500
    assert body == {"error": "Не удалось выполнить поиск по хранилищу.", "code": "error"}
    assert_private_logs(caplog, "vault_search")


def test_search_foreign_owner_denied_before_read(monkeypatch, caplog):
    failure = AsyncMock(side_effect=RuntimeError(MARKER))
    monkeypatch.setattr(vault, "search_messages", failure)
    with caplog.at_level(logging.INFO):
        status, _ = asyncio.run(request(monkeypatch, object(), f"search?q=hi&owner_id={OTHER}"))
    assert status == 403
    failure.assert_not_awaited()
    assert MARKER not in caplog.text


def test_search_known_db_failure_preserves_classified_reason(monkeypatch, caplog):
    monkeypatch.setattr(vault, "search_messages",
                        AsyncMock(side_effect=asyncpg.QueryCanceledError(MARKER)))
    with caplog.at_level(logging.INFO):
        status, body = asyncio.run(request(monkeypatch, object(), "search?q=hi"))
    assert status == 503 and body["code"] == "db_unavailable"
    assert MARKER not in body["error"]
    assert_private_logs(caplog, "vault_search", "db_unavailable")


def test_owners_admin_failure_is_sanitized(monkeypatch, caplog):
    pool = type("Pool", (), {"fetch": AsyncMock(side_effect=RuntimeError(MARKER))})()
    with caplog.at_level(logging.INFO):
        status, body = asyncio.run(request(monkeypatch, pool, "owners", admin=True))
    assert status == 500 and body["code"] == "error"
    assert_private_logs(caplog, "vault_owners")


def test_analytics_failure_preserves_503(monkeypatch, caplog):
    monkeypatch.setattr(vault_analytics, "dialog_report", AsyncMock(side_effect=RuntimeError(MARKER)))
    with caplog.at_level(logging.INFO):
        status, body = asyncio.run(request(monkeypatch, object(), "analytics"))
    assert status == 503 and MARKER not in str(body)
    assert_private_logs(caplog, "vault_analytics")


def test_status_optional_diagnostic_failure_preserves_connection(monkeypatch, caplog):
    monkeypatch.setattr(vault, "active_connection_for_owner", AsyncMock(return_value={"can_reply": True}))
    monkeypatch.setattr(vault, "get_notify_prefs",
                        AsyncMock(return_value={"notify_deleted": True, "notify_edited": False}))
    monkeypatch.setattr(vault, "diagnostics", AsyncMock(side_effect=RuntimeError(MARKER)))
    monkeypatch.setattr(api, "_resolve_bot_username", AsyncMock(return_value="fixture_bot"))
    with caplog.at_level(logging.INFO):
        status, body = asyncio.run(request(monkeypatch, object(), "status"))
    assert status == 200 and body["connected"] and body["can_reply"]
    assert body["diagnostics"] == {}
    assert_private_logs(caplog, "vault diagnostics")


class MediaPool:
    async def fetchrow(self, query, *args):
        assert args == (OWNER, CHAT, MSG)
        return {"media_file_id": "synthetic-file", "media_type": "photo",
                "media_name": "synthetic.jpg", "media_size": 10}


def test_media_download_failure_keeps_410_without_private_diagnostics(caplog):
    bot = type("Bot", (), {"get_file": AsyncMock(side_effect=RuntimeError(MARKER))})()
    with caplog.at_level(logging.INFO):
        result = asyncio.run(vault.fetch_media(MediaPool(), bot, OWNER, CHAT, MSG))
    assert result["status"] == 410 and not result["ok"]
    assert_private_logs(caplog, "vault fetch_media")


def test_outer_media_read_failure(monkeypatch, caplog):
    import aiogram

    monkeypatch.setattr(api, "_bot_token", lambda: "1:synthetic-token")
    bot = type("Bot", (), {"session": type("Session", (), {"close": AsyncMock()})()})()
    monkeypatch.setattr(aiogram, "Bot", lambda **kwargs: bot)
    monkeypatch.setattr(vault, "fetch_media", AsyncMock(side_effect=RuntimeError(MARKER)))
    with caplog.at_level(logging.INFO):
        status, body = asyncio.run(request(monkeypatch, object(), f"media/{CHAT}/{MSG}"))
    assert status == 500 and body["code"] == "error"
    bot.session.close.assert_awaited_once()
    assert_private_logs(caplog, "vault_media")


@pytest.mark.parametrize("step", ["connection", "username", "prefs"])
def test_primary_status_failure_avoids_raw_server_traceback(monkeypatch, caplog, step):
    connection = AsyncMock(return_value={"can_reply": True})
    username = AsyncMock(return_value="fixture_bot")
    prefs = AsyncMock(return_value={"notify_deleted": True, "notify_edited": False})
    diagnostics = AsyncMock(return_value={})
    {"connection": connection, "username": username, "prefs": prefs}[step].side_effect = RuntimeError(MARKER)
    monkeypatch.setattr(vault, "active_connection_for_owner", connection)
    monkeypatch.setattr(api, "_resolve_bot_username", username)
    monkeypatch.setattr(vault, "get_notify_prefs", prefs)
    monkeypatch.setattr(vault, "diagnostics", diagnostics)
    with caplog.at_level(logging.INFO):
        status, body = asyncio.run(request(monkeypatch, object(), "status"))
    assert status == 500 and body["error"] == "Не удалось прочитать состояние хранилища."
    diagnostics.assert_not_awaited()
    if step == "connection":
        username.assert_not_awaited()
    if step != "prefs":
        prefs.assert_not_awaited()
    assert_private_logs(caplog, "vault_status")
