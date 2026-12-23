"""Owner/private navigation tests for actual managed-resource notice paths."""
import asyncio
import os
from unittest.mock import AsyncMock
from uuid import UUID

import asyncpg
import pytest

from services import bot_event_notify as ben

_CONTACT = UUID("86c164c1-af75-4733-881b-216cd8428921")
_LINK = {"fn": "openContactDetail", "arg": str(_CONTACT)}
_USER = {"id": 701, "is_bot": False, "first_name": "Fixture"}


@pytest.mark.parametrize("kind", ["start", "join_request", "join"])
def test_exact_cta_is_private_only_and_never_added_to_channel_route(monkeypatch, kind):
    import config
    from aiogram.types import InlineKeyboardMarkup
    from database import db

    if InlineKeyboardMarkup.__name__ == "_Any":
        pytest.skip("requires real aiogram markup")
    monkeypatch.setattr(config, "MINI_APP_URL", "https://fixture.example/miniapp/")
    monkeypatch.setattr(ben, "_enrich", AsyncMock(return_value=6))
    monkeypatch.setattr(db, "notify_dedup_ok", AsyncMock(return_value=True))
    notify = AsyncMock(return_value=True)
    monkeypatch.setattr(db, "notify_if_enabled", notify)
    route = AsyncMock(return_value=False)
    monkeypatch.setattr(ben._routes, "deliver", route)
    pending = []
    monkeypatch.setattr(ben, "submit", lambda key, event, send: pending.append((event, send)))
    pool = AsyncMock()
    pool.fetchval.return_value = _CONTACT
    bot = object()

    async def run(mute):
        route.return_value = mute
        chat = {"id": -1001234567890, "type": "channel", "title": "Fixture"}
        if kind == "start":
            await ben.notify_start(pool, bot, 42, bot_id=31, bot_name="fixture",
                                   event=ben.start_event(_USER, 701, new=True))
        elif kind == "join_request":
            await ben.notify_join_request(pool, bot, 42, bot_id=0, cjr={"chat": chat, "from": _USER})
        else:
            await ben.notify_member_join(pool, bot, 42, bot_id=31, update={
                "chat": chat, "date": 1700000000, "old_chat_member": {"status": "left"},
                "new_chat_member": {"status": "member", "user": _USER},
            })
        event, send = pending.pop(0)
        await send([event])

    asyncio.run(run(False))
    assert route.await_args.args == (pool, bot, 42)
    kw = dict(route.await_args.kwargs)
    channel_markup = kw.pop("reply_markup")
    assert kw.pop("card")  # карточка для маршрутов с подробностями (schema_v428)
    # Куда deliver кладёт ушедшие карточки, чтобы дописать найденный номер.
    assert kw.pop("sent") == []
    assert kw == {
        "bot_id": 0 if kind == "join_request" else 31, "event": kind, "count": 1,
        "new": 1 if kind == "start" else 0,
    }
    # Ссылка на контакт в мини-аппе остаётся только в личке.
    assert not any(getattr(b, "web_app", None)
                   for row in channel_markup.inline_keyboard for b in row)
    assert notify.await_args.args[:4] == (pool, bot, 42, "new_user")
    assert notify.await_args.kwargs["link"] == _LINK
    rows = notify.await_args.kwargs["reply_markup"].inline_keyboard
    private_actions = rows[:-1]
    assert any(button.callback_data for row in private_actions for button in row)
    assert not any(button.web_app for row in private_actions for button in row)
    assert rows[-1][0].web_app.url.endswith(f"/miniapp/?open=obj:contacts.{_CONTACT}#obj:contacts.{_CONTACT}")
    assert pool.fetchval.await_args.args[1:5] == (42, 6, 701, kind)

    notify.reset_mock()
    pool.reset_mock()
    asyncio.run(run(True))
    notify.assert_not_awaited()
    pool.fetchval.assert_not_awaited()

    async def slow_link(*args):
        await asyncio.sleep(60)

    monkeypatch.setattr(ben, "_CRM_LINK_TIMEOUT_SEC", 0.01)
    pool.fetchval.side_effect = slow_link
    asyncio.run(run(False))
    notify.assert_awaited_once()
    assert notify.await_args.kwargs["link"] is None
    assert notify.await_args.kwargs["reply_markup"].inline_keyboard == private_actions


def test_fallback_identity_is_not_native_provenance_and_batch_has_no_exact_cta():
    pool = AsyncMock()

    async def run():
        unverified = (ben.start_event(None, 701, new=True),
                      ben.start_event(_USER, 702, new=True),
                      ben.start_event({"id": 701, "is_bot": True}, 701, new=True))
        for event in unverified:
            assert await ben._private_crm_contact_link(
                pool, 42, 6, [event], kind="start", bot_id=31,
            ) is None
        event = ben.start_event(_USER, 701, new=True)
        assert await ben._private_crm_contact_link(
            pool, 42, 6, [event, event], kind="start", bot_id=31,
        ) is None
        pool.fetchval.assert_not_awaited()

    asyncio.run(run())


@pytest.mark.skipif(not os.getenv("CRM_OWNED_NOTICE_TEST_DSN"), reason="disposable PostgreSQL required")
def test_sql_only_uses_exact_prelinked_owner_peer_and_active_resource():
    async def run():
        conn = await asyncpg.connect(os.environ["CRM_OWNED_NOTICE_TEST_DSN"])
        async with conn.transaction():
            await conn.execute("""
                CREATE TEMP TABLE user_leads (
                    owner_id bigint, id bigint, tg_user_id bigint, source_kind text,
                    source_bot_id bigint, source_chat_id bigint, contact_id uuid);
                CREATE TEMP TABLE unified_contacts (id uuid, owner_id bigint, telegram_user_id bigint);
                CREATE TEMP TABLE managed_bots (bot_id bigint, added_by bigint, is_active bool);
                CREATE TEMP TABLE guard_chats (owner_id bigint, chat_id bigint, is_active bool);
                CREATE TEMP TABLE managed_channels (
                    owner_id bigint, channel_id bigint, acc_id int, type text, tg_blocked_at timestamptz,
                    is_admin bool, is_creator bool);
                CREATE TEMP TABLE tg_accounts (id int, owner_id bigint, is_active bool);
                INSERT INTO managed_bots VALUES (31,42,true),(32,43,true),(33,42,false);
                INSERT INTO guard_chats VALUES (43,-1001234567890,true),(42,-1001234567890,false);
                INSERT INTO tg_accounts VALUES (1,42,true),(2,43,true);
                INSERT INTO managed_channels VALUES (42,1234567890,1,'channel',NULL,true,false);
            """)
            foreign = UUID(int=7)
            same_owner_wrong_peer = UUID(int=8)
            await conn.executemany("INSERT INTO unified_contacts VALUES ($1,$2,$3)", [
                (_CONTACT, 42, 701), (foreign, 43, 701), (same_owner_wrong_peer, 42, 702),
            ])
            await conn.executemany("INSERT INTO user_leads VALUES ($1,$2,$3,$4,$5,$6,$7)", [
                (42, 6, 701, "start", 31, 0, _CONTACT),
                (42, 7, 701, "start", 31, 0, foreign),
                (42, 8, 701, "start", 31, 0, same_owner_wrong_peer),
                (42, 9, 701, "start", 32, 0, _CONTACT),
                (42, 10, 701, "start", 33, 0, _CONTACT),
                (42, 11, 701, "start", 31, 0, None),
                (42, 12, 701, "join_request", 0, -1001234567890, _CONTACT),
                (42, 13, 701, "join", 31, -1001234567890, _CONTACT),
            ])
            event = ben.start_event(_USER, 701, new=True)

            async def resolve(lead, kind="start", bot=31, chat=0, chat_type=""):
                return await ben._private_crm_contact_link(
                    conn, 42, lead, [event], kind=kind, bot_id=bot, chat_id=chat,
                    chat_type=chat_type,
                )

            assert await resolve(6) == _LINK
            for lead, bot in [(7, 31), (8, 31), (9, 32), (10, 33), (11, 31)]:
                assert await resolve(lead, bot=bot) is None
            chat = -1001234567890
            assert await resolve(12, "join_request", 0, chat, "channel") == _LINK
            assert await resolve(13, "join", 31, chat, "channel") == _LINK
            assert await resolve(12, "join_request", 0, chat, "group") is None
            assert await resolve(12, "join", 0, chat, "channel") is None
            assert await resolve(12, "join_request", 0, chat - 1, "channel") is None
            await conn.execute("UPDATE managed_channels SET acc_id=2")
            assert await resolve(12, "join_request", 0, chat, "channel") is None
            await conn.execute("UPDATE guard_chats SET is_active=true WHERE owner_id=42")
            assert await resolve(12, "join_request", 0, chat, "channel") == _LINK
        await conn.close()

    asyncio.run(run())
