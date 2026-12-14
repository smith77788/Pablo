"""Регистрация видна постоянным администраторам в личке, с безопасной карточкой."""
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from bot.handlers import admin
from bot.handlers.admin_users import AdminUserCb


@pytest.fixture
def fixture(monkeypatch):
    monkeypatch.setattr(admin, "_NOTIFY_NEW_USERS", True)
    monkeypatch.setattr(admin, "_session_admins", {921_888})
    monkeypatch.setenv("ADMIN_IDS", "921123, 921124,921123,-100921125,+998,@channel,0,９９９,4503599627370496")
    mock_bot = SimpleNamespace(send_message=AsyncMock())
    # No DB or registration details access should be required.
    return mock_bot


async def notify(bot):
    await admin.notify_new_platform_user(bot, object(), 874_123, "new_username", "<private name>")


@pytest.mark.asyncio
async def test_off_blocks_even_configured_permanent_admins(fixture, monkeypatch):
    monkeypatch.setattr(admin, "_NOTIFY_NEW_USERS", False)
    await notify(fixture)
    fixture.send_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_only_permanent_private_id_allowlist_receives_signup_card(fixture):
    await notify(fixture)
    calls = fixture.send_message.await_args_list
    assert [call.args[0] for call in calls] == [921_123, 921_124]
    for call in calls:
        text = call.args[1]
        assert "Новая регистрация в Infragram" in text
        assert "&lt;private name&gt;" in text and "<private name>" not in text
        assert "@new_username" in text and "<code>874123</code>" in text
        assert call.kwargs["parse_mode"] == "HTML"
        buttons = [b for row in call.kwargs["reply_markup"].inline_keyboard for b in row]
        cards = [AdminUserCb.unpack(b.callback_data) for b in buttons if b.callback_data]
        assert [(c.action, c.user_id) for c in cards] == [("user_actions", 874123)]
        assert any(b.url == "https://t.me/new_username" for b in buttons)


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
    fixture.send_message.side_effect = [RuntimeError("new_username 874123 921123"), None]
    with caplog.at_level(logging.WARNING):
        await notify(fixture)
    assert fixture.send_message.await_count == 2
    assert "alert failed for 1 recipient(s)" in caplog.text
    for disallowed in ("new_username", "private name", "874123", "921123"):
        assert disallowed not in caplog.text


@pytest.mark.asyncio
async def test_without_username_still_has_identity_and_admin_card(fixture):
    await admin.notify_new_platform_user(fixture, object(), 874_123, None, "Ирина")
    call = fixture.send_message.await_args
    assert "Ирина" in call.args[1] and "874123" in call.args[1]
    assert "не указано" in call.args[1]
    buttons = [b for row in call.kwargs["reply_markup"].inline_keyboard for b in row]
    cards = [AdminUserCb.unpack(b.callback_data) for b in buttons if b.callback_data]
    assert [(c.action, c.user_id) for c in cards] == [("user_actions", 874123)]
    assert any(b.url == "tg://user?id=874123" for b in buttons)


@pytest.mark.asyncio
@pytest.mark.parametrize("username", ['name\" onclick=\"bad', "https://phish.example", "bad-name", "юзер"])
async def test_untrusted_username_cannot_become_a_link(fixture, username):
    await admin.notify_new_platform_user(fixture, object(), 874_123, username, "Ирина")
    call = fixture.send_message.await_args
    assert username not in call.args[1]
    buttons = [b for row in call.kwargs["reply_markup"].inline_keyboard for b in row]
    assert {b.url for b in buttons if b.url} == {"tg://user?id=874123"}


@pytest.mark.asyncio
@pytest.mark.parametrize("user_id", [0, -100123, True, "874123", 2**52])
async def test_invalid_identity_is_not_announced(fixture, user_id):
    await admin.notify_new_platform_user(fixture, object(), user_id, None, "Ирина")
    fixture.send_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_name_cannot_add_fake_identity_lines(fixture):
    await admin.notify_new_platform_user(fixture, object(), 874_123, None, "Ирина\nID Telegram: 1\r\nАдмин")
    text = fixture.send_message.await_args.args[1]
    assert text.count("\nID Telegram:") == 1
    assert "Ирина ID Telegram: 1 Админ" in text
    assert "ID Telegram: <code>874123</code>" in text


@pytest.mark.asyncio
async def test_card_button_cannot_read_data_after_admin_access_is_denied(fixture, monkeypatch):
    from bot.handlers import admin_users

    await notify(fixture)
    buttons = [b for row in fixture.send_message.await_args.kwargs["reply_markup"].inline_keyboard for b in row]
    data = AdminUserCb.unpack(next(b.callback_data for b in buttons if b.callback_data))
    monkeypatch.setattr(admin_users, "_is_admin", lambda uid: False)
    fetch = AsyncMock()
    monkeypatch.setattr(admin_users.db, "get_user_info", fetch)
    cb = SimpleNamespace(from_user=SimpleNamespace(id=921_123), answer=AsyncMock(),
                         message=SimpleNamespace(edit_text=AsyncMock()))
    await admin_users.cb_user_actions(cb, data, object())
    fetch.assert_not_awaited()
    cb.message.edit_text.assert_not_awaited()
    assert cb.answer.await_args.kwargs["show_alert"] is True
