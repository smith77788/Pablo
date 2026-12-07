"""Dedicated exact CRM notification tests; no Telegram, no real queue writes."""
import asyncio
from urllib.parse import parse_qs, urlsplit

import pytest
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo

from services import lead_desk, notify_outbox


CONTACT = "12345678-1234-4234-8234-123456789abc"
OTHER = "12345678-1234-4234-8234-123456789abd"
OWNER = 100_000_001


def _old_markup():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="Карточка в боте", callback_data="old_callback")],
    ])


def test_exact_uuid_survives_notification_outbox_serialization():
    old = _old_markup()
    changed = lead_desk._crm_reminder_markup(
        f"https://fixture.invalid?keep=1%2B2&crm_contact={OTHER}#obsolete", CONTACT.upper(), old)
    markup = notify_outbox._markup_from_text(notify_outbox._markup_to_text(changed))
    button, = markup.inline_keyboard[0]
    assert button.text == "💼 Открыть CRM-карточку"
    assert isinstance(button.web_app, WebAppInfo)
    url = urlsplit(button.web_app.url)
    assert (url.scheme, url.hostname, url.path) == ("https", "fixture.invalid", "/miniapp/")
    assert url.fragment == "crm_contact:" + CONTACT
    assert parse_qs(url.query) == {"keep": ["1+2"], "crm_contact": [CONTACT]}
    # Сверяем ПОСЛЕ того же круга сериализации, а не с объектом в памяти.
    # Проектная раскраска кнопок (`bot/utils/button_styles`) ставится
    # ГЛОБАЛЬНО и назад не снимается: если её установил любой другой набор
    # в том же прогоне, у восстановленной из JSON кнопки появляется `style`,
    # которого нет у собранной здесь. Файл был зелёным в одиночку и красным
    # в наборе — это вопрос к изоляции теста, а не к продукту; нас же тут
    # интересует ровно одно: прежние кнопки доехали без изменений.
    kept = notify_outbox._markup_from_text(notify_outbox._markup_to_text(old))
    assert markup.inline_keyboard[1:] == kept.inline_keyboard
    assert len(old.inline_keyboard) == 1


@pytest.mark.parametrize("url,contact", [
    ("", CONTACT), ("http://fixture.invalid", CONTACT), ("https://railway.app", CONTACT),
    ("https://user:pass@fixture.invalid/miniapp/", CONTACT),
    ("https://fixture.invalid", "&other=1"), ("https://fixture.invalid", CONTACT + "\n"),
    ("https://fixture.invalid", CONTACT.replace("-", "")),
])
def test_invalid_configuration_preserves_old_actions(url, contact):
    old = _old_markup()
    assert lead_desk._crm_reminder_markup(url, contact, old) is old


def test_reminder_uses_authoritative_crm_uuid_and_only_queues_to_the_owner(monkeypatch):
    import config
    from services.contacts_hub import crm_engine

    calls = []

    async def to_crm(pool, user, lead):
        assert (pool, user, lead["contact_id"]) == (None, OWNER, OTHER)
        return {"contact_id": CONTACT}

    async def upsert(pool, owner, contact, data):
        calls.append(("upsert", owner, contact, data))

    async def enqueue(pool, owner, pref, text, markup, delay_s):
        calls.append(("enqueue", owner, pref, markup, delay_s))
        return True

    monkeypatch.setattr(config, "MINI_APP_URL", "https://fixture.invalid/miniapp/")
    monkeypatch.setattr(lead_desk, "to_crm", to_crm)
    monkeypatch.setattr(crm_engine, "upsert_crm", upsert)
    monkeypatch.setattr(notify_outbox, "enqueue", enqueue)
    lead = {"tg_user_id": 10000002, "contact_id": OTHER}
    res = asyncio.run(lead_desk.schedule_reminder(None, OWNER, lead, "1h", _old_markup()))
    assert res["queued"] is True
    assert calls[0][:3] == ("upsert", OWNER, CONTACT)
    _, owner, pref, markup, delay_s = calls[1]
    assert (owner, pref, delay_s) == (OWNER, "lead_reminder", 3600)
    assert urlsplit(markup.inline_keyboard[0][0].web_app.url).fragment == "crm_contact:" + CONTACT


def test_real_crm_route_checks_authenticated_owner_without_link_credentials(monkeypatch):
    from uuid import UUID
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer
    from services import mini_app_api, mini_app_uch
    from services.mini_app_auth import make_token

    secret = "synthetic-fixture-key-no-live-telegram"
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: secret)
    calls = []

    class Pool:
        async def fetchrow(self, sql, cid, owner):
            assert "WHERE id=$1 AND owner_id=$2" in sql
            calls.append((cid, owner))
            if (cid, owner) == (UUID(CONTACT), OWNER):
                return {"id": cid, "first_name": "Точный клиент"}

    async def run():
        app = web.Application()
        mini_app_uch.setup_routes(app, Pool())
        async with TestClient(TestServer(app)) as client:
            path = f"/api/miniapp/uch/contacts/{CONTACT}?view=crm-card"
            for token_owner, expected in ((None, 401), (OWNER + 1, 404), (OWNER, 200)):
                header = {"Authorization": "Bearer " + make_token(token_owner, secret)} if token_owner else None
                async with client.get(path, headers=header) as res:
                    assert res.status == expected
                    if expected == 200:
                        assert (await res.json())["contact"]["id"] == CONTACT
                    else:
                        assert "contact" not in await res.json()
        assert calls == [(UUID(CONTACT), OWNER + 1), (UUID(CONTACT), OWNER)]

    asyncio.run(run())
