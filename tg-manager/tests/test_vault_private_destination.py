"""Sensitive Vault bot output needs both a scoped actor and a private destination."""
from datetime import datetime, timezone
from types import SimpleNamespace as N
from unittest.mock import AsyncMock

import pytest

from bot.handlers import business_vault as v


def msg(kind, chat_id, *, date=None):
    return N(
        from_user=N(id=101,is_bot=False),
        chat=N(type=kind, id=chat_id),
        date=datetime(2026,1,1,tzinfo=timezone.utc) if date is None else date,
        bot=N(get_me=AsyncMock(return_value=N(username="fixture_vault_bot"))),
        answer=AsyncMock(),
        edit_text=AsyncMock(),
        text="synthetic reply",
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("kind,chat_id", [("group", -12), ("supergroup", -12), ("private", 102)])
async def test_vault_screen_non_own_destination_rejects_before_read(monkeypatch, kind, chat_id):
    active = AsyncMock(return_value={"can_reply": True})
    render = AsyncMock(return_value=("fixture preview", object()))
    monkeypatch.setattr(v.vault, "active_connection_for_owner", active)
    monkeypatch.setattr(v, "render_dialog_list", render)
    message = msg(kind, chat_id)

    await v.cmd_vault(message, object())

    active.assert_not_awaited()
    render.assert_not_awaited()
    message.answer.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("kind,chat_id,date", [("private", 101, None), ("private", 101, 0),
                                               ("supergroup", -12, None), ("private", 102, None)])
async def test_vault_callback_card_requires_accessible_own_private_destination(
    monkeypatch, kind, chat_id, date,
):
    from services import vault_dialogs
    set_state = AsyncMock()
    render = AsyncMock(return_value=("fixture body", None))
    monkeypatch.setattr(vault_dialogs, "set_state", set_state)
    monkeypatch.setattr(v, "render_dialog_card", render)
    message = msg(kind, chat_id, date=date)
    data = N(a="open", c=7, f="all", p=0)
    callback = N(from_user=N(id=101,is_bot=False), message=message, answer=AsyncMock())

    await v.on_vault_cb(callback, data, object(), object())

    if kind == "private" and chat_id == 101 and date is None:
        assert set_state.await_args.args[1:] == (101, 7)
        assert render.await_args.args[1:3] == (101, 7)
        message.edit_text.assert_awaited_once()
    else:
        set_state.assert_not_awaited()
        render.assert_not_awaited()
        message.edit_text.assert_not_awaited()
        message.answer.assert_not_awaited()
        callback.answer.assert_awaited_once()


@pytest.mark.asyncio
async def test_vault_reply_rejects_non_private_before_state_or_transport(monkeypatch):
    send = AsyncMock(return_value={"ok": True})
    render = AsyncMock(return_value=("fixture body", None))
    monkeypatch.setattr(v.vault, "send_reply", send)
    monkeypatch.setattr(v, "render_dialog_card", render)
    state = N(get_data=AsyncMock(return_value={"vault_chat": 7}), clear=AsyncMock())
    message = msg("group", -12)

    await v.on_vault_reply_text(message, object(), object(), state)

    state.get_data.assert_not_awaited()
    state.clear.assert_not_awaited()
    send.assert_not_awaited()
    message.answer.assert_not_awaited()


@pytest.mark.asyncio
async def test_private_owner_gets_screen_and_preview(monkeypatch):
    active = AsyncMock(return_value={"can_reply": True})
    preview_markup = object()
    render = AsyncMock(return_value=("fixture preview", preview_markup))
    monkeypatch.setattr(v.vault, "active_connection_for_owner", active)
    monkeypatch.setattr(v, "render_dialog_list", render)
    message = msg("private", 101)
    pool = object()

    await v.cmd_vault(message, pool)

    active.assert_awaited_once_with(pool, 101)
    render.assert_awaited_once_with(pool, 101, "all", 0)
    assert message.answer.await_args.args == ("fixture preview",)
    assert message.answer.await_args.kwargs["reply_markup"] is preview_markup


@pytest.mark.asyncio
async def test_vault_inline_callback_with_no_message_denies_before_lookup(monkeypatch):
    render = AsyncMock()
    monkeypatch.setattr(v, "render_dialog_list", render)
    callback = N(from_user=N(id=101,is_bot=False), message=None, answer=AsyncMock())

    await v.on_vault_cb(callback, N(a="list", c=0, f="all", p=0), object(), object())

    render.assert_not_awaited()
    callback.answer.assert_awaited_once()


@pytest.mark.asyncio
async def test_private_reply_fsm_remains_owner_scoped(monkeypatch):
    send = AsyncMock(return_value={"ok": True, "message_id": 4})
    render = AsyncMock(return_value=("fixture body", None))
    monkeypatch.setattr(v.vault, "send_reply", send)
    monkeypatch.setattr(v, "render_dialog_card", render)
    state = N(get_data=AsyncMock(return_value={"vault_chat": 7}), clear=AsyncMock())
    message = msg("private", 101)
    bot, pool = object(), object()

    await v.on_vault_reply_text(message, bot, pool, state)

    send.assert_awaited_once_with(pool, bot, 101, 7, "synthetic reply")
    assert render.await_args.args[:3] == (pool, 101, 7)
    assert "fixture body" in message.answer.await_args.args[0]


@pytest.mark.asyncio
async def test_business_conversation_is_not_an_own_bot_dm(monkeypatch):
    active = AsyncMock()
    monkeypatch.setattr(v.vault, "active_connection_for_owner", active)
    message = msg("private", 101)
    message.business_connection_id = "fixture-connection"

    await v.cmd_vault(message, object())

    active.assert_not_awaited()
    message.answer.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("actor", [None, N(id=101,is_bot=True), N(id=-101,is_bot=False),
                                   N(id=True,is_bot=False), N(id=101)])
async def test_unverified_actor_is_rejected_even_for_private_context(monkeypatch, actor):
    message = msg("private", 101)
    message.from_user = actor
    active = AsyncMock()
    monkeypatch.setattr(v.vault, "active_connection_for_owner",active)
    await v.cmd_vault(message,object())
    active.assert_not_awaited()
    message.answer.assert_not_awaited()


@pytest.mark.asyncio
async def test_callback_uses_requesting_actor_not_the_bots_message_author(monkeypatch):
    render=AsyncMock(return_value=("synthetic preview",None))
    monkeypatch.setattr(v,"render_dialog_card",render)
    message=msg("private",101)
    message.from_user=N(id=800,is_bot=True)  # the bot posted its own navigation card
    callback=N(from_user=N(id=101,is_bot=False),message=message,answer=AsyncMock())
    await v.on_vault_cb(callback,N(a="msgs",c=7,f="all",p=0),object(),object())
    assert render.await_args.args[1:3] == (101,7)
    message.edit_text.assert_awaited_once()


@pytest.mark.asyncio
async def test_actual_telegram_inaccessible_message_stops_rendering(monkeypatch):
    from aiogram.types import InaccessibleMessage

    message = InaccessibleMessage.model_validate({
        "chat": {"id":101,"type":"private","first_name":"Owner"},
        "message_id":1,"date":0,
    })
    render = AsyncMock()
    monkeypatch.setattr(v,"render_dialog_card",render)
    callback=N(from_user=N(id=101,is_bot=False),message=message,answer=AsyncMock())
    await v.on_vault_cb(callback, N(a="msgs",c=7,f="all",p=0), object(), object())
    render.assert_not_awaited()
    callback.answer.assert_awaited_once_with()


@pytest.mark.asyncio
@pytest.mark.parametrize("surface",["inline","business_reply","missing_date","forged_chat_id"])
async def test_denied_variants_do_not_access_archive_or_fsm(monkeypatch,surface):
    message=msg("private",101)
    state=N(get_data=AsyncMock(),clear=AsyncMock())
    render=AsyncMock()
    monkeypatch.setattr(v,"render_dialog_card",render)
    callback=N(from_user=N(id=101,is_bot=False),message=message,answer=AsyncMock())
    if surface=="inline":
        callback.inline_message_id="anonymous-fixture"
        await v.on_vault_cb(callback,N(a="msgs",c=7,f="all",p=0),object(),state)
        callback.answer.assert_awaited_once_with()
    else:
        if surface=="business_reply":
            message.business_connection_id="synthetic-boundary"
        elif surface=="missing_date":
            message.date=None
        else:
            message.chat.id=True
        await v.on_vault_reply_text(message,object(),object(),state)
    render.assert_not_awaited()
    state.get_data.assert_not_awaited()
    state.clear.assert_not_awaited()
    message.answer.assert_not_awaited()


@pytest.mark.asyncio
async def test_confirmed_reply_without_archive_receipt_does_not_invite_retry(monkeypatch):
    send = AsyncMock(return_value={"ok": True, "message_id": 4, "archive_recorded": False})
    render = AsyncMock()
    monkeypatch.setattr(v.vault, "send_reply", send)
    monkeypatch.setattr(v, "render_dialog_card", render)
    state = N(get_data=AsyncMock(return_value={"vault_chat": 7}), clear=AsyncMock())
    message = msg("private", 101)
    await v.on_vault_reply_text(message, object(), object(), state)
    send.assert_awaited_once()
    render.assert_not_awaited()
    message.answer.assert_awaited_once()
    assert "подтвердил отправку" in message.answer.await_args.args[0]
    assert "не отправляйте" in message.answer.await_args.args[0]


@pytest.mark.asyncio
async def test_confirmed_reply_with_failed_card_keeps_sent_receipt(monkeypatch, caplog):
    send = AsyncMock(return_value={"ok": True, "message_id": 4})
    render = AsyncMock(side_effect=RuntimeError("private-fixture-marker"))
    monkeypatch.setattr(v.vault, "send_reply", send)
    monkeypatch.setattr(v, "render_dialog_card", render)
    state = N(get_data=AsyncMock(return_value={"vault_chat": 7}), clear=AsyncMock())
    message = msg("private", 101)
    await v.on_vault_reply_text(message, object(), object(), state)
    send.assert_awaited_once()
    render.assert_awaited_once()
    message.answer.assert_awaited_once()
    assert "подтвердил отправку" in message.answer.await_args.args[0]
    assert "не отправляйте" in message.answer.await_args.args[0]
    assert "private-fixture-marker" not in caplog.text


@pytest.mark.asyncio
async def test_unknown_reply_exception_is_not_a_retry_instruction(monkeypatch, caplog):
    send = AsyncMock(side_effect=RuntimeError("private-fixture-marker"))
    monkeypatch.setattr(v.vault, "send_reply", send)
    state = N(get_data=AsyncMock(return_value={"vault_chat": 7}), clear=AsyncMock())
    message = msg("private", 101)
    await v.on_vault_reply_text(message, object(), object(), state)
    send.assert_awaited_once()
    message.answer.assert_awaited_once()
    assert "не подтверждена" in message.answer.await_args.args[0]
    assert "не повторяйте" in message.answer.await_args.args[0]
    assert "private-fixture-marker" not in caplog.text


@pytest.mark.asyncio
async def test_extracted_reply_receipt_rechecks_private_destination(monkeypatch):
    from bot.handlers.vault_reply_receipt import finish_vault_reply

    send = AsyncMock()
    render = AsyncMock()
    monkeypatch.setattr(v.vault, "send_reply", send)
    message = msg("group", -12)
    await finish_vault_reply(message, object(), object(), 101, 7, {}, render)
    await finish_vault_reply(message, object(), object(), None, 7, {}, render)
    one = msg("private", 1)
    one.from_user.id = 1
    await finish_vault_reply(one, object(), object(), True, 7, {}, render)
    one.answer.assert_not_awaited()
    send.assert_not_awaited()
    render.assert_not_awaited()
    message.answer.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("chat_id", ["invalid", True, 1.5])
async def test_malformed_fsm_chat_never_dispatches(monkeypatch, chat_id):
    send = AsyncMock()
    monkeypatch.setattr(v.vault, "send_reply", send)
    state = N(get_data=AsyncMock(return_value={"vault_chat": chat_id}), clear=AsyncMock())
    message = msg("private", 101)
    await v.on_vault_reply_text(message, object(), object(), state)
    send.assert_not_awaited()
    message.answer.assert_awaited_once()
    assert "не отправлялся" in message.answer.await_args.args[0]
