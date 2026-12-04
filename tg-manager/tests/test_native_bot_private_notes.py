"""Owner-only bot notes in Telegram: handlers and scoped SQL, no live Telegram."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from bot.callbacks import BotCb, NoteCb
from bot.handlers import bots, notes
from database import db


def _event(uid: int, chat_type: str = "private", chat_id: int | None = None):
    chat = SimpleNamespace(type=chat_type, id=uid if chat_id is None else chat_id)
    msg = SimpleNamespace(chat=chat, from_user=SimpleNamespace(id=uid), text="Новая заметка",
                          edit_text=AsyncMock(), answer=AsyncMock())
    cb = SimpleNamespace(message=msg, from_user=msg.from_user, answer=AsyncMock())
    return cb, msg


def _state():
    return SimpleNamespace(get_data=AsyncMock(return_value={"bot_id": 508}), clear=AsyncMock(),
                           update_data=AsyncMock(), set_state=AsyncMock())


@pytest.mark.asyncio
@pytest.mark.parametrize(("uid", "chat_type", "visible"), [(51, "private", True),
                                                          (52, "private", False),
                                                          (51, "group", False)])
async def test_bot_card_shows_note_and_editor_only_to_owner_in_private(monkeypatch, uid, chat_type, visible):
    cb, message = _event(uid, chat_type)
    monkeypatch.setattr(db, "get_bot", AsyncMock(return_value={
        "bot_id": 508, "added_by": 51, "username": "sample_bot", "note": "PRIVATE&NOTE",
    }))
    monkeypatch.setattr(db, "get_audience_count", AsyncMock(return_value=4))
    await bots.cb_select(cb, BotCb(action="select", bot_id=508), object())
    edit = message.edit_text.await_args
    assert ("PRIVATE&amp;NOTE" in edit.args[0]) is visible
    buttons = [b.text for line in edit.kwargs["reply_markup"].inline_keyboard for b in line]
    assert ("📝 Заметка" in buttons) is visible


@pytest.mark.asyncio
async def test_editor_rejects_group_before_lookup_and_shared_user_after_scoped_lookup(monkeypatch):
    load = AsyncMock(return_value=None)
    monkeypatch.setattr(db, "get_owned_bot_note", load)
    pool = object()
    state = _state()
    cb, _ = _event(51, "group")
    args = NoteCb(action="edit", bot_id=508)
    await notes.cb_note_edit(cb, args, pool, state)
    load.assert_not_awaited()
    assert "личке" in cb.answer.await_args.args[0]

    outsider, _ = _event(52)
    await notes.cb_note_edit(outsider, args, pool, state)
    load.assert_awaited_once_with(pool, 508, 52)
    assert "не найден" in outsider.answer.await_args.args[0]
    state.set_state.assert_not_awaited()


@pytest.mark.asyncio
async def test_owner_editor_escapes_note_and_sets_state(monkeypatch):
    monkeypatch.setattr(db, "get_owned_bot_note", AsyncMock(return_value={"note": "<частная>"}))
    state = _state()
    cb, message = _event(51)
    await notes.cb_note_edit(cb, NoteCb(action="edit", bot_id=508), object(), state)
    assert "&lt;частная&gt;" in message.edit_text.await_args.args[0]
    state.update_data.assert_awaited_once_with(bot_id=508)


@pytest.mark.asyncio
@pytest.mark.parametrize(("result", "message_part"), [(True, "Заметка сохранена"), (False, "не сохранена")])
async def test_save_reports_actual_write_result(monkeypatch, result, message_part):
    save = AsyncMock(return_value=result)
    monkeypatch.setattr(db, "save_bot_note", save)
    _, message = _event(51)
    state = _state()
    pool = object()
    await notes.msg_note_text(message, state, pool)
    save.assert_awaited_once_with(pool, 508, 51, "Новая заметка")
    state.clear.assert_awaited_once()
    assert message_part in message.answer.await_args.args[0]
    assert message.answer.await_args.kwargs["reply_markup"].inline_keyboard


@pytest.mark.asyncio
async def test_expired_editor_has_safe_route_back_without_writing(monkeypatch):
    save = AsyncMock()
    monkeypatch.setattr(db, "save_bot_note", save)
    _, message = _event(51)
    state = _state()
    state.get_data.return_value = {}
    await notes.msg_note_text(message, state, object())
    save.assert_not_awaited()
    state.clear.assert_awaited_once()
    assert message.answer.await_args.kwargs["reply_markup"].inline_keyboard


@pytest.mark.asyncio
async def test_too_long_input_does_not_write_or_discard_editor(monkeypatch):
    save = AsyncMock()
    monkeypatch.setattr(db, "save_bot_note", save)
    _, message = _event(51)
    state = _state()
    message.text = "а" * 2001
    await notes.msg_note_text(message, state, object())
    save.assert_not_awaited()
    state.clear.assert_not_awaited()
    assert "2000" in message.answer.await_args.args[0]
    assert message.answer.await_args.kwargs["reply_markup"].inline_keyboard


@pytest.mark.asyncio
async def test_editor_does_not_echo_or_write_in_group(monkeypatch):
    save = AsyncMock()
    monkeypatch.setattr(db, "save_bot_note", save)
    _, message = _event(51, "group", 300)
    await notes.msg_note_text(message, _state(), object())
    message.answer.assert_not_awaited()
    save.assert_not_awaited()


@pytest.mark.asyncio
async def test_sql_checks_owner_and_archive_and_only_reads_note():
    pool = SimpleNamespace(fetchrow=AsyncMock(return_value=None), execute=AsyncMock(return_value="UPDATE 0"))
    assert await db.get_owned_bot_note(pool, 508, 51) is None
    assert await db.save_bot_note(pool, 508, 51, "x") is False
    read = pool.fetchrow.await_args.args
    write = pool.execute.await_args.args
    assert read[0].startswith("SELECT note FROM")
    for call in (read, write):
        assert "bot_id=$1 AND added_by=$2 AND deleted_at IS NULL" in call[0]
        assert call[1:3] == (508, 51)
