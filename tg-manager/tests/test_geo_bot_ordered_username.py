"""The ordered @ candidates stay inside one synthetic BotFather dialog."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from services import account_manager


@pytest.mark.parametrize(("reply", "expected", "wait"), [
    ("Sorry, this username is already taken. Please try something different.", "moskva_dostavkabot", None),
    ("Too many attempts, try again in 120 seconds", None, 120),
    ("Request result unknown.", None, None),
])
@pytest.mark.asyncio
async def test_ordered_bot_only_retries_an_explicit_conflict(monkeypatch, reply, expected, wait):
    fake_success = "Done. " + "123456789" + ":" + "x" * 37
    responses = {
        "/newbot": "Choose a name for your bot.",
        "Доставка Москва": "Now choose a username for your bot.",
        "dostavka_moskvabot": reply,
        "moskva_dostavkabot": fake_success,
    }

    class BotFatherFixture:
        def __init__(self):
            self.sent = []

        async def connect(self):
            pass

        async def get_entity(self, _name):
            return SimpleNamespace(id=777)

        async def send_message(self, _entity, content):
            assert content in responses, f"unexpected message: {content}"
            self.sent.append(content)

        async def get_messages(self, _entity, limit=1):
            text = responses[self.sent[-1]] if self.sent else "previous reply"
            return [SimpleNamespace(id=100 + len(self.sent), sender_id=777, text=text)]

    client = BotFatherFixture()
    monkeypatch.setattr(account_manager, "_make_client", lambda *a, **k: client)
    monkeypatch.setattr(account_manager, "safe_disconnect", AsyncMock())
    monkeypatch.setattr(account_manager.asyncio, "sleep", AsyncMock())
    result = await account_manager.create_bot_via_botfather(
        "synthetic-session", "Доставка Москва", "dostavka_moskvabot",
        username_alternatives=["moskva_dostavkabot", "dostavka_moskva1bot"],
    )
    assert result.get("username") == expected and result.get("flood_wait") == wait
    assert client.sent == [
        "/newbot", "Доставка Москва", "dostavka_moskvabot", *([expected] if expected else [])
    ]


def test_saved_bot_addresses_cannot_mix_suffix_styles():
    from services.geo_username_fallback import saved_alternatives

    plan = {"username_alternatives": {"help_townbot": ["town_helpbot", "town_help_bot"]}}
    assert saved_alternatives(plan, "help_townbot", suffix="bot") == ["town_helpbot"]
    assert saved_alternatives(plan, "help_townbot", suffix="_bot") == ["town_help_bot"]
