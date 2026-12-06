"""Only synthetic Telegram inputs and an in-memory export are used here."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from bot.handlers import my_data


def _message(uid=42, chat_id=42, chat_type="private"):
    return SimpleNamespace(
        from_user=SimpleNamespace(id=uid) if uid is not None else None,
        chat=SimpleNamespace(id=chat_id, type=chat_type),
        answer=AsyncMock(),
        answer_document=AsyncMock(),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("message", [
    _message(uid=567, chat_id=42),
    _message(uid=None),
    _message(chat_type="supergroup"),
])
async def test_private_commands_ignore_unverified_sender(message, monkeypatch):
    export = AsyncMock(return_value=(b"fake-zip", {"channels": 1}))
    delete = AsyncMock(return_value={"deleted": {"channels": 1}})
    monkeypatch.setattr(my_data.owner_data, "export_owner_data", export)
    monkeypatch.setattr(my_data.owner_data, "delete_owner_data", delete)

    await my_data.cmd_my_data(message, object())
    await my_data.cmd_delete_my_data(
        message, SimpleNamespace(args=my_data.CONFIRM_WORD), object())

    export.assert_not_awaited()
    delete.assert_not_awaited()
    message.answer.assert_not_awaited()
    message.answer_document.assert_not_awaited()


@pytest.mark.asyncio
async def test_matching_private_sender_gets_only_their_requested_export(monkeypatch):
    message = _message()
    pool = object()
    export = AsyncMock(return_value=(b"synthetic-archive", {"channels": 2}))
    monkeypatch.setattr(my_data.owner_data, "export_owner_data", export)
    await my_data.cmd_my_data(message, pool)

    export.assert_awaited_once_with(pool, 42)
    message.answer_document.assert_awaited_once()
    args = message.answer_document.await_args
    assert args.args[0].data == b"synthetic-archive"
    assert "42" not in args.args[0].filename
    assert "2 записей" in args.kwargs["caption"]
    assert "Храните его в закрытом месте" in args.kwargs["caption"]


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["export", "delivery"])
async def test_export_failure_has_clear_private_fallback_and_no_sensitive_logs(
    stage, monkeypatch, caplog,
):
    payload = "SYNTHETIC_PRIVATE_ERROR_DO_NOT_REPEAT"
    message = _message()
    error = RuntimeError(payload)
    export = AsyncMock(return_value=(b"synthetic-archive", {"channels": 1}))
    if stage == "export":
        export.side_effect = error
    else:
        message.answer_document.side_effect = error
    monkeypatch.setattr(my_data.owner_data, "export_owner_data", export)

    await my_data.cmd_my_data(message, object())

    notes = [call.args[0] for call in message.answer.await_args_list]
    assert "❌" in notes[-1] and payload not in " ".join(notes)
    assert "Настройки → Мои данные" in notes[-1]
    assert payload not in caplog.text
    if stage == "export":
        message.answer_document.assert_not_awaited()
    else:
        message.answer_document.assert_awaited_once()
        assert "не удалось подтвердить отправку" in notes[-1].lower()


@pytest.mark.asyncio
async def test_uncertain_delete_does_not_claim_rollback_or_log_raw_failure(monkeypatch, caplog):
    message = _message()
    payload = "SYNTHETIC_COMMIT_ERROR_DO_NOT_REPEAT"
    delete = AsyncMock(side_effect=ConnectionError(payload))
    monkeypatch.setattr(my_data.owner_data, "delete_owner_data", delete)
    await my_data.cmd_delete_my_data(
        message, SimpleNamespace(args=my_data.CONFIRM_WORD), object())

    reply = message.answer.await_args.args[0]
    assert "не удалось подтвердить" in reply.lower()
    assert payload not in reply and payload not in caplog.text


@pytest.mark.asyncio
async def test_delete_confirmation_and_known_transaction_failure_remain_distinct(monkeypatch):
    message = _message()
    delete = AsyncMock(side_effect=my_data.owner_data.OwnerDataDeleteError(["synthetic_table"]))
    monkeypatch.setattr(my_data.owner_data, "delete_owner_data", delete)
    pool = object()
    await my_data.cmd_delete_my_data(message, SimpleNamespace(args=""), pool)
    delete.assert_not_awaited()
    assert my_data.CONFIRM_WORD in message.answer.await_args.args[0]

    await my_data.cmd_delete_my_data(
        message, SimpleNamespace(args=my_data.CONFIRM_WORD), pool)
    delete.assert_awaited_once_with(pool, 42)
    assert "ничего не изменено" in message.answer.await_args.args[0]
