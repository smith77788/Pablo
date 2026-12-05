"""Native invitation picks show a copyable link, never send to the lead."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from bot.callbacks import LeadCb
from bot.handlers import lead_actions as actions


def callback(*, owner=123, chat_type="private"):
    return SimpleNamespace(from_user=SimpleNamespace(id=owner), answer=AsyncMock(),
                           message=SimpleNamespace(chat=SimpleNamespace(id=owner, type=chat_type),
                                                   edit_text=AsyncMock()))


@pytest.mark.asyncio
async def test_same_name_channels_pack_distinct_callbacks(monkeypatch):
    cb = callback()
    monkeypatch.setattr(actions.ld, "get_lead", AsyncMock(return_value={"id": 9}))
    pool = SimpleNamespace(fetch=AsyncMock(return_value=[
        {"id": 1, "title": "Пример", "username": "example_first"},
        {"id": 2, "title": "Пример", "username": "example_second"},
        {"id": 3, "title": "Дубликат", "username": "@EXAMPLE_FIRST"},
        {"id": 4, "title": "Непубличная ссылка", "username": "+private"},
    ]))
    bot = SimpleNamespace(send_message=AsyncMock())
    await actions.cb_lead_invite(cb, LeadCb(action="inv", lead=9), bot, pool)
    assert pool.fetch.await_args.args[1:] == (123, 13, 0)
    dm = bot.send_message.await_args
    assert dm.args[0] == 123
    buttons = [row[0] for row in dm.kwargs["reply_markup"].inline_keyboard]
    assert [LeadCb.unpack(button.callback_data).arg for button in buttons] == ["c1", "c2"]
    assert [button.text for button in buttons] == [
        "Пример · @example_first", "Пример · @example_second"
    ]


@pytest.mark.asyncio
async def test_pick_only_resolves_owner_resource_and_copies_public_link(monkeypatch):
    cb = callback()
    monkeypatch.setattr(actions.ld, "get_lead", AsyncMock(return_value={"id": 9}))
    pool = object()
    resolver = AsyncMock(return_value={"title": "Test <abc>", "url": "https://t.me/example_first"})
    monkeypatch.setattr(actions.ld, "resolve_resource", resolver)
    deliver = AsyncMock(side_effect=AssertionError("must not send to lead"))
    monkeypatch.setattr(actions, "_deliver", deliver)

    await actions.cb_lead_invite_pick(cb, LeadCb(action="iv", lead=9, arg="c1"), pool)
    resolver.assert_awaited_once_with(pool, 123, "c1")
    edit = cb.message.edit_text.await_args
    assert "Test &lt;abc&gt;" in edit.args[0]
    assert "Ничего не отправлено" in edit.args[0]
    rows = edit.kwargs["reply_markup"].inline_keyboard
    assert rows[0][0].copy_text.text == "https://t.me/example_first"
    assert rows[1][0].url == "https://t.me/example_first"
    assert LeadCb.unpack(rows[2][0].callback_data).arg == "c"
    deliver.assert_not_awaited()


@pytest.mark.asyncio
async def test_group_callback_and_old_send_button_never_read_or_send(monkeypatch):
    cb = callback(chat_type="group")
    getter = AsyncMock(side_effect=AssertionError("should not read"))
    monkeypatch.setattr(actions.ld, "get_lead", getter)
    await actions.cb_lead_invite_pick(cb, LeadCb(action="iv", lead=9, arg="c1"), object())
    await actions.cb_lead_invite_legacy(cb)
    assert cb.answer.await_count == 2
    assert all(call.kwargs["show_alert"] for call in cb.answer.await_args_list)
    cb.message.edit_text.assert_not_awaited()


@pytest.mark.asyncio
async def test_no_destination_shows_actionable_error(monkeypatch):
    cb = callback()
    monkeypatch.setattr(actions.ld, "get_lead", AsyncMock(return_value={"id": 9, "source_bot_id": 11}))
    pool = SimpleNamespace(fetch=AsyncMock(return_value=[]))
    bot = SimpleNamespace(send_message=AsyncMock())
    await actions.cb_lead_invite_bot_menu(cb, LeadCb(action="ib", lead=9), bot, pool)
    assert pool.fetch.await_args.args[1:] == (123, 11, 13, 0)
    assert "@username" in cb.answer.await_args.args[0]
    assert cb.answer.await_args.kwargs["show_alert"]
    bot.send_message.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("result", [None, {"title": "Bad link", "url": "https://t.me.evil.test/example_first"}])
async def test_deleted_foreign_or_non_public_resource_stays_unavailable(monkeypatch, result):
    cb = callback()
    monkeypatch.setattr(actions.ld, "get_lead", AsyncMock(return_value={"id": 9}))
    resolver = AsyncMock(return_value=result)
    monkeypatch.setattr(actions.ld, "resolve_resource", resolver)
    pool = object()
    await actions.cb_lead_invite_pick(cb, LeadCb(action="iv", lead=9, arg="c10"), pool)
    resolver.assert_awaited_once_with(pool, 123, "c10")
    cb.message.edit_text.assert_not_awaited()
    assert cb.answer.await_args.kwargs["show_alert"]
    assert "Публичная ссылка недоступна" in cb.answer.await_args.args[0]


@pytest.mark.asyncio
async def test_back_reuses_existing_private_menu(monkeypatch):
    cb = callback()
    monkeypatch.setattr(actions.ld, "get_lead", AsyncMock(return_value={"id": 9}))
    pool = SimpleNamespace(fetch=AsyncMock(return_value=[
        {"id": 2, "title": "Пример", "username": "example_first"},
    ]))
    bot = SimpleNamespace(send_message=AsyncMock())
    await actions.cb_lead_invite_back(cb, LeadCb(action="ivback", lead=9, arg="c"), bot, pool)
    cb.message.edit_text.assert_awaited_once()
    bot.send_message.assert_not_awaited()

@pytest.mark.asyncio
async def test_native_picker_reaches_thirteenth_destination_without_messaging_recipient(monkeypatch):
    cb = callback()
    monkeypatch.setattr(actions.ld, "get_lead", AsyncMock(return_value={"id": 9}))
    rows = [{"id": i, "title": f"Канал {i}", "username": f"channel_{i:03}"}
            for i in range(1, 14)]
    pool = SimpleNamespace(fetch=AsyncMock(side_effect=[rows, rows[-1:]]))
    bot = SimpleNamespace(send_message=AsyncMock())
    await actions.cb_lead_invite(cb, LeadCb(action="inv", lead=9), bot, pool)
    buttons = bot.send_message.await_args.kwargs["reply_markup"].inline_keyboard
    next_page = LeadCb.unpack(buttons[-1][-1].callback_data)
    assert next_page.action == "ivpage" and next_page.arg == "c1"
    assert len(buttons) == 13
    await actions.cb_lead_invite_page(cb, next_page, bot, pool)
    assert pool.fetch.await_args.args[1:] == (123, 13, 12)
    edited = cb.message.edit_text.await_args
    second_page = edited.kwargs["reply_markup"].inline_keyboard
    assert LeadCb.unpack(second_page[0][0].callback_data).arg == "c13"
    assert LeadCb.unpack(second_page[1][0].callback_data).arg == "c0"
    bot.send_message.assert_awaited_once()
    assert bot.send_message.await_args.args[0] == 123


@pytest.mark.asyncio
async def test_untrusted_paging_callback_never_touches_contacts_or_database():
    cb = callback(chat_type="group")
    pool = SimpleNamespace(fetch=AsyncMock())
    bot = SimpleNamespace(send_message=AsyncMock())
    await actions.cb_lead_invite_page(cb, LeadCb(action="ivpage", lead=9, arg="c1"), bot, pool)
    assert cb.answer.await_args.kwargs["show_alert"]
    pool.fetch.assert_not_awaited()
    bot.send_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_postgres_pages_only_distinct_valid_owner_resources(monkeypatch):
    import os

    import asyncpg

    dsn = os.getenv("INFRAGRAM_TEST_DSN")
    if not dsn:
        pytest.skip("requires disposable PostgreSQL")
    monkeypatch.setattr(actions.ld, "get_lead", AsyncMock(return_value={"id": 9, "source_bot_id": 701}))
    conn = await asyncpg.connect(dsn)
    try:
        await conn.execute("""
            CREATE TEMP TABLE managed_channels (id bigint, owner_id bigint, title text, username text);
            CREATE TEMP TABLE managed_bots (bot_id bigint, added_by bigint, first_name text,
                                            username text, is_active bool, added_at timestamptz);
            INSERT INTO managed_channels
              SELECT k, 123, 'Канал', 'network_' || lpad(k::text, 3, '0')
              FROM generate_series(1,26) AS k;
            INSERT INTO managed_channels VALUES
              (99,123,'Дубликат','@NETWORK_001'), (100,123,'Личное','+my-invite'),
              (101,124,'Чужой','foreign_owner');
            INSERT INTO managed_bots
              SELECT 700+k, 123, 'Бот', 'example_' || lpad(k::text, 3, '0') || 'bot', true, now()
              FROM generate_series(1,15) AS k;
            INSERT INTO managed_bots VALUES (900,124,'Чужой','foreign_bot',true, now()),
                                            (901,123,'Выключен','disabled_bot',false, now());
        """)
        for prefix, expected in [('c', [99] + list(range(2,27))), ('b', list(range(702,716)))]:
            cb = callback()
            bot = SimpleNamespace(send_message=AsyncMock())
            await actions._invite_picker(cb, 9, bot, conn, prefix=prefix)
            kb = bot.send_message.await_args.kwargs["reply_markup"]
            ids = []
            while True:
                choices = [LeadCb.unpack(button.callback_data)
                           for row in kb.inline_keyboard for button in row]
                ids.extend(int(c.arg[1:]) for c in choices if c.action == "iv")
                next_button = next((button for row in kb.inline_keyboard for button in row
                                    if button.text == "Следующие →"), None)
                if not next_button:
                    break
                await actions.cb_lead_invite_page(cb, LeadCb.unpack(next_button.callback_data), bot, conn)
                kb = cb.message.edit_text.await_args.kwargs["reply_markup"]
            assert ids == expected
            bot.send_message.assert_awaited_once()
    finally:
        await conn.close()
