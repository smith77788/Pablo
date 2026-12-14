"""The /app entry is a single read-only public WebApp link to the app home.

The «Рабочий центр» screen was removed, so /app no longer offers a button that
deep-links to #workcenter — only the plain «Открыть приложение» button remains.
"""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import config
from bot.handlers import admin, start


@pytest.mark.asyncio
async def test_app_keyboard_opens_only_the_app_home(monkeypatch):
    monkeypatch.setattr(config, "MINI_APP_URL", "https://example.net?token=private&uid=17#old")
    message = SimpleNamespace(from_user=SimpleNamespace(id=17), answer=AsyncMock())
    await start.cmd_app(message)
    args = message.answer.await_args.kwargs
    buttons = [button for row in args["reply_markup"].inline_keyboard for button in row]
    assert [button.web_app.url for button in buttons] == ["https://example.net/miniapp/"]
    assert all(button.callback_data is None for button in buttons)
    # The removed screen must not leave a dead deep-link behind.
    assert not any("#workcenter" in button.web_app.url for button in buttons)
    assert not any("Рабочий центр" in button.text for button in buttons)


@pytest.mark.asyncio
async def test_app_missing_url_has_no_dead_button(monkeypatch):
    monkeypatch.setattr(config, "MINI_APP_URL", "https://operator:secret@example.net")
    monkeypatch.setattr(admin, "is_admin", lambda _uid: False)
    message = SimpleNamespace(from_user=SimpleNamespace(id=17), answer=AsyncMock())
    await start.cmd_app(message)
    args = message.answer.await_args
    assert "временно недоступно" in args.args[0]
    assert "/menu" in args.args[0]
    assert "reply_markup" not in args.kwargs


@pytest.mark.parametrize("value", ["http://example.net", "https://railway.app:443", "https://", "https://example.net:bad"])
def test_bad_urls_are_rejected(value):
    assert not start._app_entry_url(value)
