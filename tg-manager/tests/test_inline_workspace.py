from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from bot.handlers import inline_workspace as ui
from services import inline_catalog as catalog


def test_home_is_action_first_and_sharing_is_separate(monkeypatch):
    monkeypatch.setattr(ui, "app_button", lambda *args: None)
    text, keys = ui.home()
    assert "Рабочий стол" in text
    all_buttons = [b for row in keys.inline_keyboard for b in row]
    assert [b.text for b in all_buttons[:2]] == ["📊 Сводка", "📋 Мои операции"]
    assert all_buttons[-1].text == "↗ Поделиться карточкой"
    assert all(b.switch_inline_query is None for b in all_buttons)
    assert ui.WorkspaceCb.unpack(all_buttons[0].callback_data).view == "stats"


def test_search_navigates_to_personal_tool_not_publishing():
    start = catalog.workspace_start("id:guard")
    assert start == "ws_pv_guard" and catalog.is_workspace_start(start)
    assert catalog.workspace_start("") == "infragram_work"
    text, keys = ui.tool("guard", 0)
    assert "Модерация" in text
    assert keys.inline_keyboard[0][0].callback_data.startswith("guard:menu")
    assert keys.inline_keyboard[1][0].callback_data.startswith("igw:card_share:")
    assert not any(b.switch_inline_query for row in keys.inline_keyboard for b in row)


@pytest.mark.asyncio
async def test_private_tool_open_and_group_noop(monkeypatch):
    monkeypatch.setattr(ui, "app_button", lambda *args: None)
    user = SimpleNamespace(id=92)
    msg = SimpleNamespace(chat=SimpleNamespace(type="group", id=-1234), from_user=user,
                          answer=AsyncMock())
    await ui.open_workspace(msg, "ws_pv_guard")
    msg.answer.assert_not_awaited()
    msg.chat = SimpleNamespace(type="private", id=92)
    await ui.open_workspace(msg, "ws_pv_guard")
    assert msg.answer.await_count == 1
    assert "Модерация" in msg.answer.await_args.args[0]


@pytest.mark.asyncio
async def test_detail_is_owner_scoped_and_keeps_same_message():
    data = {"id": 514, "op_type": "test", "status": "partial", "label": "<тест>",
            "done_items": 2, "total_items": 3}
    pool = SimpleNamespace(fetchrow=AsyncMock(return_value=data))
    msg = SimpleNamespace(chat=SimpleNamespace(id=930, type="private"), edit_text=AsyncMock())
    callback = SimpleNamespace(message=msg, from_user=SimpleNamespace(id=930), answer=AsyncMock())
    await ui.workspace_callback(callback, ui.WorkspaceCb(view="detail", key="514"), pool)
    sql, owner, ident = pool.fetchrow.await_args.args
    assert "WHERE owner_id=$1 AND id=$2" in sql
    assert (owner, ident) == (930, 514)
    text = msg.edit_text.await_args.args[0]
    assert "&lt;тест&gt;" in text and "частично" in text and "2 из 3" in text


@pytest.mark.asyncio
async def test_database_failure_is_not_rendered_as_zero_or_success():
    pool = SimpleNamespace(fetchrow=AsyncMock(side_effect=TimeoutError()))
    msg = SimpleNamespace(chat=SimpleNamespace(id=931, type="private"), edit_text=AsyncMock())
    callback = SimpleNamespace(message=msg, from_user=SimpleNamespace(id=931), answer=AsyncMock())
    await ui.workspace_callback(callback, ui.WorkspaceCb(view="stats"), pool)
    assert "Не удалось" in msg.edit_text.await_args.args[0]
    keys = msg.edit_text.await_args.kwargs["reply_markup"]
    assert keys.inline_keyboard[0][0].text == "Повторить"


@pytest.mark.asyncio
async def test_wrong_chat_cannot_read_any_data():
    pool = SimpleNamespace(fetchrow=AsyncMock())
    msg = SimpleNamespace(chat=SimpleNamespace(id=123, type="private"), edit_text=AsyncMock())
    callback = SimpleNamespace(message=msg, from_user=SimpleNamespace(id=456), answer=AsyncMock())
    await ui.workspace_callback(callback, ui.WorkspaceCb(view="stats"), pool)
    pool.fetchrow.assert_not_awaited()
    msg.edit_text.assert_not_awaited()


@pytest.mark.asyncio
async def test_operations_keyset_is_read_only_and_displays_a_next_page():
    data = [dict(id=i, label="Операция", op_type="task", status="pending")
            for i in range(57, 50, -1)]
    pool = SimpleNamespace(fetch=AsyncMock(return_value=data))
    items = await ui.recent_ops(pool, 56, 58)
    sql, owner, cursor, states = pool.fetch.await_args.args
    assert "WHERE owner_id=$1" in sql and "id<$2" in sql and "ORDER BY id DESC LIMIT 7" in sql
    assert (owner, cursor, states) == (56, 58, None)
    _, keys = ui.operations_panel(items)
    nav = next(b for row in keys.inline_keyboard for b in row if b.text == "Раньше →")
    assert ui.WorkspaceCb.unpack(nav.callback_data).key == "all,52"


@pytest.mark.asyncio
async def test_live_sql_visibility_with_postgres():
    import os
    import asyncpg

    dsn = os.getenv("INFRAGRAM_TEST_DSN")
    if not dsn:
        pytest.skip("requires isolated PostgreSQL")
    conn = await asyncpg.connect(dsn)
    try:
        tx = conn.transaction()
        await tx.start()
        try:
            rows = await conn.fetch(
                """INSERT INTO operation_queue(owner_id, op_type, status, done_items, total_items,
                                               label, finished_at)
                   VALUES (91301, 'test', 'running', 1, 3, 'mine', null),
                          (91301, 'test', 'partial', 1, 2, 'partial', now()),
                          (91302, 'test', 'paused', 0, 5, 'another account', null)
                   RETURNING id,owner_id""")
            mine = [r["id"] for r in rows if r["owner_id"] == 91301]
            other = next(r["id"] for r in rows if r["owner_id"] == 91302)
            stat = await ui.read_stats(conn, 91301)
            assert dict(stat) == {"running": 1, "waiting": 0, "attention": 0, "done": 0, "issues": 1}
            assert {r["id"] for r in await ui.recent_ops(conn, 91301)} == set(mine)
            assert [r["id"] for r in await ui.recent_ops(conn, 91301, group="issues")] == [mine[1]]
            assert [r["id"] for r in await ui.recent_ops(conn, 91301, group="active")] == [mine[0]]
            assert await ui.recent_ops(conn, 91301, group="attention") == []
            assert await ui.one_op(conn, 91301, other) is None
            assert (await ui.one_op(conn, 91301, mine[0]))["label"] == "mine"
        finally:
            await tx.rollback()
    finally:
        await conn.close()


@pytest.mark.parametrize(("key", "wanted"), [
    ("issues,50", ("issues", 50)),
    ("attention", ("attention", None)),
    ("1", ("all", 1)),
    ("issues,2147483648", ("issues", None)),
    ("bad,1", ("all", None)),
    ("issues,+5", ("issues", None)),
])
def test_filter_and_cursor_roundtrip_and_reject_invalid_choices(key, wanted):
    assert ui.parse_ops_key(key) == wanted


def test_detail_navigation_keeps_origin_and_exposes_no_raw_diagnostics(monkeypatch):
    monkeypatch.setattr(ui, "app_button", lambda *args: None)
    result = {"id": 30, "label": "Выполнение", "op_type": "draft", "status": "failed",
              "done_items": 0, "total_items": 10, "retry_count": 2, "max_retries": 3,
              "error_msg": "secret token or provider payload"}
    text, buttons = ui.detail_panel(result, "issues", 150)
    assert "2 из 3" in text and "secret" not in text
    assert ui.parse_detail_key(ui.WorkspaceCb.unpack(buttons.inline_keyboard[0][0].callback_data).key) == (
        30, "issues", 150,
    )
    assert ui.WorkspaceCb.unpack(buttons.inline_keyboard[-1][0].callback_data).key == "issues,150"


def test_approval_and_schedule_use_only_actual_state():
    from datetime import datetime, timezone

    scheduled = datetime(2026, 12, 6, 12, 30, tzinfo=timezone.utc)
    row = {"status": "pending", "requires_approval": True,
           "scheduled_for": scheduled, "approved_at": None}
    assert "подтвердят" in ui._status_hint(row)
    row["approved_at"] = scheduled
    assert "06.12 12:30" in ui._status_hint(row)  # пояс владельца апдейта, вне апдейта — UTC
    assert "не применён" in ui._status_hint({"status": "running", "pause_requested": True})


@pytest.mark.asyncio
async def test_search_card_round_trip_keeps_query_results_and_page(monkeypatch):
    monkeypatch.setattr(ui, "app_button", lambda *args: None)
    key = catalog.search_key(catalog.CARDS)
    shown, page, _ = catalog.preview_page(catalog.CARDS, 1)
    message = SimpleNamespace(chat=SimpleNamespace(id=115, type="private"), edit_text=AsyncMock())
    callback = SimpleNamespace(message=message, from_user=SimpleNamespace(id=115), answer=AsyncMock())

    async def click(button):
        await ui.workspace_callback(callback, ui.WorkspaceCb.unpack(button.callback_data), None)
        return message.edit_text.await_args.kwargs["reply_markup"]

    _, buttons = ui.tools(key, page)
    for row in buttons.inline_keyboard:
        assert all(len(b.callback_data.encode()) <= 64 for b in row)
    details = await click(buttons.inline_keyboard[0][0])
    assert shown[0].title in message.edit_text.await_args.args[0]
    back = details.inline_keyboard[-1][0]
    assert back.text == "← К результатам"
    assert (await click(back)).inline_keyboard == buttons.inline_keyboard
    details = await click(buttons.inline_keyboard[0][0])
    share = await click(details.inline_keyboard[-2][0])
    from bot.handlers import share_cards
    share_back = share_cards.CardPreviewCb.unpack(share.inline_keyboard[-1][0].callback_data)
    assert (share_back.action, share_back.key, share_back.page) == ("list", key, page)
