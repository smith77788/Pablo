"""Ассистент: раздавать и забирать доступ может только владелец.

Дефект (assistant/bot.py): /grant и /revoke были доступны любому админу.
Выданный через /grant человек мог выдать доступ кому угодно дальше и
забрать его у других приглашённых, а /model <id> переключал платную модель.
"""
from __future__ import annotations

import importlib
import sys
import types

import pytest

ROOT = __import__("pathlib").Path(__file__).resolve().parents[2]


@pytest.fixture
def assistant(tmp_path, monkeypatch):
    try:
        import httpx  # noqa: F401
    except ImportError:
        stub = types.ModuleType("httpx")
        stub.__getattr__ = lambda name: type(name, (Exception,), {})
        monkeypatch.setitem(sys.modules, "httpx", stub)
    monkeypatch.syspath_prepend(str(ROOT))
    monkeypatch.setenv("ASSISTANT_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("ASSISTANT_ADMIN_IDS", "")
    for name in [m for m in sys.modules if m == "assistant" or m.startswith("assistant.")]:
        monkeypatch.delitem(sys.modules, name)
    state = importlib.import_module("assistant.state")
    bot = importlib.import_module("assistant.bot")
    sent: list[tuple[int, str]] = []
    monkeypatch.setattr(bot.tg, "send_message", lambda chat, text, *a, **k: sent.append((chat, text)))
    ab = bot.AssistantBot.__new__(bot.AssistantBot)
    ab.state = state.BotState()
    return state, ab, sent


def test_granted_admin_cannot_grant_further(assistant):
    state, ab, sent = assistant
    owner = state.DEFAULT_ADMIN_ID
    ab._handle_command(1, owner, "/grant 1001")
    assert ab.state.is_admin(1001)
    ab._handle_command(2, 1001, "/grant 2002")
    assert not ab.state.is_admin(2002), "приглашённый раздал доступ дальше"
    ab._handle_command(2, 1001, "/grant 3003")
    ab._handle_command(1, owner, "/grant 3003")
    ab._handle_command(2, 1001, "/revoke 3003")
    assert ab.state.is_admin(3003), "приглашённый забрал доступ у другого"


def test_granted_admin_cannot_switch_the_paid_model(assistant):
    state, ab, sent = assistant
    ab._handle_command(1, state.DEFAULT_ADMIN_ID, "/grant 1001")
    before = ab.state.model
    ab._handle_command(2, 1001, "/model anthropic/claude-opus-x")
    assert ab.state.model == before
    ab._handle_command(2, 1001, "/model")
    assert "Текущая модель" in sent[-1][1]


def test_owner_still_manages_access(assistant):
    state, ab, sent = assistant
    owner = state.DEFAULT_ADMIN_ID
    ab._handle_command(1, owner, "/grant 1001")
    ab._handle_command(1, owner, "/revoke 1001")
    assert not ab.state.is_admin(1001)
    assert not ab.state.revoke(owner)
