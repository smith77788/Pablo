"""The platform signup alert is opt-out, permanent-admin-only and data-minimal."""
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from bot.handlers import admin


@pytest.fixture
def fixture(monkeypatch):
    monkeypatch.setattr(admin, "_NOTIFY_NEW_USERS", True)
    monkeypatch.setattr(admin, "_session_admins", {921_888})
    monkeypatch.setenv("ADMIN_IDS", "921123, 921124,921123,-100921125,+998,@channel,0,９９９,4503599627370496")
    mock_bot = SimpleNamespace(send_message=AsyncMock())
    # No DB or registration details access should be required.
    return mock_bot


async def notify(bot):
    await admin.notify_new_platform_user(bot, object(), 874_123, "private-username", "<private name>")


@pytest.mark.asyncio
async def test_off_blocks_even_configured_permanent_admins(fixture, monkeypatch):
    monkeypatch.setattr(admin, "_NOTIFY_NEW_USERS", False)
    await notify(fixture)
    fixture.send_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_only_permanent_private_id_allowlist_and_generic_text(fixture):
    await notify(fixture)
    assert [call.args for call in fixture.send_message.await_args_list] == [
        (921_123, "🆕 Новая регистрация в Infragram."),
        (921_124, "🆕 Новая регистрация в Infragram."),
    ]
    assert all(not call.kwargs for call in fixture.send_message.await_args_list)


@pytest.mark.asyncio
@pytest.mark.parametrize("config", [None, "", "0,-100123, @public, invalid"])
async def test_without_valid_permanent_admin_never_sends(fixture, monkeypatch, config):
    if config is None:
        monkeypatch.delenv("ADMIN_IDS")
    else:
        monkeypatch.setenv("ADMIN_IDS", config)
    await notify(fixture)
    fixture.send_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_failure_does_not_leak_identifiers_or_stop_next_dm(fixture, caplog):
    fixture.send_message.side_effect = [RuntimeError("private-username 874123 921123"), None]
    with caplog.at_level(logging.WARNING):
        await notify(fixture)
    assert fixture.send_message.await_count == 2
    assert "alert failed for 1 recipient(s)" in caplog.text
    for disallowed in ("private-username", "private name", "874123", "921123"):
        assert disallowed not in caplog.text
