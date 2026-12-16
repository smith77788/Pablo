"""Backup retries require a rejection, not merely a missing delivery receipt."""
import asyncio
from unittest.mock import AsyncMock

import pytest
from aiogram.exceptions import TelegramForbiddenError, TelegramNetworkError, TelegramRetryAfter
from aiogram.methods import SendDocument

from services import db_backup


def _transport(monkeypatch, outcomes):
    monkeypatch.setattr(db_backup, "_PART_LIMIT", 3)
    sleep = AsyncMock()
    monkeypatch.setattr(db_backup.asyncio, "sleep", sleep)
    bot = type("Bot", (), {})()
    bot.send_document = AsyncMock(side_effect=outcomes)
    return bot, sleep


def _names(bot):
    return [call.args[1].filename.rsplit(".", 1)[-1]
            for call in bot.send_document.await_args_list]


@pytest.mark.parametrize("error_type", [TelegramNetworkError, TelegramForbiddenError])
def test_unconfirmed_or_permanent_refusal_does_not_repeat_part(monkeypatch, error_type):
    method = SendDocument(chat_id=7, document="synthetic")
    refusal = error_type(method=method, message="synthetic rejection or missing response")
    bot, sleep = _transport(monkeypatch, [None, refusal, None, None])
    with pytest.raises(error_type) as exc:
        asyncio.run(db_backup.send_backup(bot, 7, b"abcdefg"))
    assert exc.value is refusal
    assert _names(bot) == ["part001of003", "part002of003"]
    assert [call.args[0] for call in sleep.await_args_list] == [0.5]


def test_explicit_rate_refusal_waits_and_retries_only_rejected_part(monkeypatch, caplog):
    method = SendDocument(chat_id=7, document="synthetic")
    refusal = TelegramRetryAfter(method=method, message="RAW_PRIVATE_PROVIDER_TEXT", retry_after=7)
    bot, sleep = _transport(monkeypatch, [None, refusal, None, None])
    assert asyncio.run(db_backup.send_backup(bot, 7, b"abcdefg")) == 3
    assert _names(bot) == ["part001of003", "part002of003", "part002of003", "part003of003"]
    assert [call.args[0] for call in sleep.await_args_list] == [0.5, 7, 0.5, 0.5]
    assert "RAW_PRIVATE_PROVIDER_TEXT" not in caplog.text


def test_long_rate_refusal_is_not_retried_early(monkeypatch):
    method = SendDocument(chat_id=7, document="synthetic")
    refusal = TelegramRetryAfter(method=method, message="synthetic", retry_after=3600)
    bot, sleep = _transport(monkeypatch, [refusal, None, None, None])
    with pytest.raises(TelegramRetryAfter):
        asyncio.run(db_backup.send_backup(bot, 7, b"abcdefg"))
    assert _names(bot) == ["part001of003"]
    sleep.assert_not_awaited()


def test_typed_refusal_respects_retry_attempt_limit(monkeypatch):
    method = SendDocument(chat_id=7, document="synthetic")
    refusal = TelegramRetryAfter(method=method, message="synthetic", retry_after=2)
    bot, sleep = _transport(monkeypatch, [refusal, refusal, refusal, None])
    with pytest.raises(TelegramRetryAfter):
        asyncio.run(db_backup.send_backup(bot, 7, b"abcdefg"))
    assert _names(bot) == ["part001of003"] * 3
    assert [call.args[0] for call in sleep.await_args_list] == [2, 2]


def test_cancel_during_wait_never_sends_another_part(monkeypatch):
    method = SendDocument(chat_id=7, document="synthetic")
    refusal = TelegramRetryAfter(method=method, message="synthetic", retry_after=2)
    bot, sleep = _transport(monkeypatch, [refusal, None])
    sleep.side_effect = asyncio.CancelledError()
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(db_backup.send_backup(bot, 7, b"abcdefg"))
    assert _names(bot) == ["part001of003"]
    sleep.assert_awaited_once_with(2)
