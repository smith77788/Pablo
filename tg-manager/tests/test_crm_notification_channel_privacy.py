"""Карточка нового пользователя в канале — только по выбору владельца.

#360 перевёл канал уведомлений на обезличенную сводку безусловно, и владелец,
заводивший канал ради карточки (имя, TG ID, @username, телефон, кнопки),
потерял её. Теперь это настройка маршрута (schema_v428, `details`): по
умолчанию карточка с меню, выключено — только счётчик для каналов, которые
видят посторонние. Ссылка на CRM в мини-аппе в канал не уходит никогда.
"""
import asyncio
import os
from unittest.mock import AsyncMock

import pytest

from services import bot_event_notify as notice
from services import bot_notify_routes as routes

OWNER, BOT, PEER = 1900311, 1900312, 1900313
SOURCE, DEST, FOREIGN = -1001900314, -1001900315, -1001900316
USER = {"id": PEER, "first_name": "PrivateName", "username": "privatehandle", "is_bot": False}
CHAT = {"id": SOURCE, "title": "PrivateSourceName", "type": "channel"}
EXPECTED = {
    "start": "👤 <b>Запуски бота: 1</b> · новых: 1",
    "join_request": "📨 <b>Заявки на вступление: 1</b>",
    "join": "👥 <b>Новые участники: 1</b>",
}


async def _emit(kind, pool, bot, pending, batch=1):
    if kind == "start":
        await notice.notify_start(pool, bot, OWNER, bot_id=BOT, bot_name="PrivateBotName",
                                  event=notice.start_event(USER, PEER, new=True))
    elif kind == "join_request":
        await notice.notify_join_request(pool, bot, OWNER, bot_id=BOT, via_bot="PrivateBotName",
            cjr={"chat": CHAT, "from": USER, "bio": "PrivateBio", "invite_link": {"name": "PrivateInvite"}})
    else:
        await notice.notify_member_join(pool, bot, OWNER, bot_id=BOT, via_bot="PrivateBotName",
            update={"chat": CHAT, "date": 1700010000, "old_chat_member": {"status": "left"},
                    "new_chat_member": {"status": "member", "user": USER}})
    event, send = pending.pop()
    await send([event] * batch)


@pytest.fixture
def harness(monkeypatch):
    from database import db

    async def enrich(pool, owner, batch, **kwargs):
        for item in batch:
            item["phone"] = "+15550100001"
            item["phone_state"] = "visible"
        return 96

    pending = []
    public_transport = AsyncMock()
    private_transport = AsyncMock(return_value=True)
    monkeypatch.setattr(notice, "submit", lambda key, event, send: pending.append((event, send)))
    monkeypatch.setattr(notice, "_enrich", enrich)
    monkeypatch.setattr(db, "notify_dedup_ok", AsyncMock(return_value=True))
    monkeypatch.setattr(db, "notify_if_enabled", private_transport)
    return pending, public_transport, private_transport


@pytest.mark.parametrize("kind", EXPECTED)
def test_detailed_channel_gets_the_card_with_actions(monkeypatch, harness, kind):
    """Регресс 08.12.2026: в канал приходило «Запуски бота: 1 · новых: 1»."""
    pending, public, private = harness
    pool = AsyncMock()
    pool.fetchval.return_value = None
    monkeypatch.setattr(routes, "list_routes", AsyncMock(return_value=[{
        "id": 1, "chat_id": DEST, "enabled": True, "mute_dm": True, "events": [kind],
        "bot_ids": [BOT],
    }]))
    bot = type("FakeBot", (), {"send_message": public})()
    asyncio.run(_emit(kind, pool, bot, pending))
    public.assert_awaited_once()
    dest, text = public.await_args.args
    assert dest == DEST and text != EXPECTED[kind]
    assert f"<code>{PEER}</code>" in text and "@privatehandle" in text
    assert "+15550100001" in text
    markup = public.await_args.kwargs["reply_markup"]
    buttons = [b for row in markup.inline_keyboard for b in row]
    assert any((b.callback_data or "").startswith("lead:crm:") for b in buttons)
    assert not any(getattr(b, "web_app", None) for b in buttons)
    private.assert_not_awaited()  # «без лички» и доставлено в канал


@pytest.mark.parametrize("kind", EXPECTED)
def test_channel_carries_only_counts_private_dm_keeps_identity(monkeypatch, harness, kind):
    pending, public, private = harness
    pool = AsyncMock()
    pool.fetchval.return_value = None
    monkeypatch.setattr(routes, "list_routes", AsyncMock(return_value=[{
        "id": 1, "chat_id": DEST, "enabled": True, "mute_dm": False, "events": [kind], "bot_ids": [BOT],
        "details": False,
    }]))
    bot = type("FakeBot", (), {"send_message": public})()
    asyncio.run(_emit(kind, pool, bot, pending))
    public.assert_awaited_once()
    assert public.await_args.args == (DEST, EXPECTED[kind])
    assert public.await_args.kwargs["reply_markup"] is None
    private.assert_awaited_once()
    text = private.await_args.args[4]
    assert "@privatehandle" in text and "+15550100001" in text
    assert private.await_args.args[2] == OWNER
    assert private.await_args.kwargs["reply_markup"] is not None


@pytest.mark.skipif(not os.getenv("CRM_OWNED_NOTICE_TEST_DSN"), reason="disposable PostgreSQL required")
def test_real_route_scope_mute_fallback_and_route_removal(harness):
    import asyncpg

    pending, public, private = harness
    bot = type("FakeBot", (), {"send_message": public})()

    async def run():
        conn = await asyncpg.connect(os.environ["CRM_OWNED_NOTICE_TEST_DSN"])
        try:
            async with conn.transaction():
                await conn.execute("""
                    CREATE TEMP TABLE bot_notify_routes (LIKE public.bot_notify_routes INCLUDING ALL);
                """)
                await conn.execute("""
                    INSERT INTO bot_notify_routes
                        (id,owner_id,name,chat_id,chat_title,bot_ids,events,mute_dm,enabled,details)
                    VALUES
                        (501,$1,'wanted',$3,'fixture title',ARRAY[$2::bigint],ARRAY['start'],true,true,false),
                        (502,$1::bigint+1,'wrong owner',$4,'fixture title',ARRAY[$2::bigint],ARRAY['start'],true,true,false),
                        (503,$1,'disabled',$4,'fixture title',ARRAY[$2::bigint],ARRAY['start'],true,false,false),
                        (504,$1,'wrong bot',$4,'fixture title',ARRAY[$2::bigint+1],ARRAY['start'],true,true,false),
                        (505,$1,'wrong event',$4,'fixture title',ARRAY[$2::bigint],ARRAY['join'],true,true,false)
                """, OWNER, BOT, DEST, FOREIGN)
                await _emit("start", conn, bot, pending, batch=2)
                public.assert_awaited_once()
                assert public.await_args.args == (DEST, "👤 <b>Запуски бота: 2</b> · новых: 2")
                assert public.await_args.kwargs["reply_markup"] is None
                private.assert_not_awaited()

                public.reset_mock(side_effect=True)
                public.side_effect = RuntimeError("bot was kicked")
                await _emit("start", conn, bot, pending)
                private.assert_awaited_once()
                assert private.await_args.args[2] == OWNER
                assert await conn.fetchval(
                    "SELECT last_error IS NOT NULL FROM bot_notify_routes WHERE id=501")
                assert not await conn.fetchval(
                    "SELECT last_error IS NOT NULL FROM bot_notify_routes WHERE id=502")

                public.reset_mock(side_effect=True)
                private.reset_mock()
                assert await routes.delete_route(conn, OWNER, 501)
                await _emit("start", conn, bot, pending)
                public.assert_not_awaited()
                private.assert_awaited_once()
        finally:
            await conn.close()

    asyncio.run(run())


def test_route_lookup_failure_does_not_drop_private_notice(harness):
    pending, public, private = harness
    pool = AsyncMock()
    pool.fetch.side_effect = RuntimeError("fixture route storage unavailable")
    pool.fetchval.return_value = None
    bot = type("FakeBot", (), {"send_message": public})()
    asyncio.run(_emit("join_request", pool, bot, pending))
    public.assert_not_awaited()
    private.assert_awaited_once()
    assert private.await_args.args[2] == OWNER
    text = private.await_args.args[4]
    assert "PrivateBio" in text and "PrivateInvite" in text


@pytest.mark.parametrize(("kind", "count", "new"), [
    ("other", 1, 0), ("start", "name", 0), ("start", True, 0),
    ("start", 1, "name"), ("start", 1, 2), ("join", 0, 0),
])
def test_route_rejects_non_aggregate_inputs_before_looking_up_channels(kind, count, new):
    pool, bot = AsyncMock(), AsyncMock()
    assert asyncio.run(routes.deliver(
        pool, bot, OWNER, bot_id=BOT, event=kind, count=count, new=new,
    )) is False
    pool.fetch.assert_not_awaited()
    bot.send_message.assert_not_awaited()
