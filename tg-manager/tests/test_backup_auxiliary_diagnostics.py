"""Backup diagnostics must not log inputs or exception bodies."""
import asyncio
import hashlib
import logging
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from services import db_backup as backup

MARKER = "synthetic-private-diagnostic"


def assert_sanitized(caplog, diagnostic):
    records = [r for r in caplog.records
               if r.name == backup.__name__ and diagnostic in r.getMessage()]
    assert len(records) == 1
    assert MARKER not in caplog.text
    assert records[0].exc_info is None


def test_bad_backup_chat_setting_does_not_echo_value(monkeypatch, caplog):
    monkeypatch.setenv("DB_BACKUP_CHAT_ID", MARKER)
    monkeypatch.setitem(sys.modules, "config", SimpleNamespace(ADMIN_IDS=[1234]))
    assert backup.backup_chat_id() == 1234
    assert_sanitized(caplog, "DB_BACKUP_CHAT_ID")
    monkeypatch.setenv("DB_BACKUP_CHAT_ID", "-100123")
    assert backup.backup_chat_id() == -100123


def test_vault_failure_keeps_explicit_key_without_logging_exception(monkeypatch, caplog):
    monkeypatch.setenv("DB_BACKUP_KEY", "synthetic-configured-key")

    def no_vault():
        raise RuntimeError(MARKER)

    monkeypatch.setitem(sys.modules, "services.token_vault", SimpleNamespace(_decrypt_keys=no_vault))
    assert backup._backup_keys() == [hashlib.sha256(b"synthetic-configured-key").digest()]
    assert_sanitized(caplog, "token_vault")
    assert "RuntimeError" in caplog.text


@pytest.mark.asyncio
async def test_upload_failure_is_not_retried_and_not_logged_with_its_body(monkeypatch, caplog):
    # База повторяет часть только по подтверждённому отказу Telegram
    # (TelegramRetryAfter, #565); любая другая ошибка уходит вызывающему без
    # повтора и без записи её текста в служебный лог.
    send = AsyncMock(side_effect=[RuntimeError(MARKER), None])
    sleep = AsyncMock()
    monkeypatch.setattr(backup.asyncio, "sleep", sleep)
    monkeypatch.setattr(backup, "_SEND_ATTEMPTS", 2)
    with pytest.raises(RuntimeError):
        await backup.send_backup(SimpleNamespace(send_document=send), 1234, b"synthetic payload")
    assert send.await_count == 1
    assert sleep.await_count == 0
    assert MARKER not in caplog.text


@pytest.mark.asyncio
async def test_outer_loop_does_not_log_exception_body_and_propagates_cancel(monkeypatch, caplog):
    monkeypatch.setenv("DB_BACKUP_ENABLED", "1")
    monkeypatch.setenv("DB_BACKUP_CHAT_ID", "1234")
    monkeypatch.setenv("DB_BACKUP_DRILL_EVERY", "0")
    tick = AsyncMock(side_effect=[OSError(MARKER), asyncio.CancelledError()])
    sleep = AsyncMock()
    monkeypatch.setattr(backup.asyncio, "sleep", sleep)
    monkeypatch.setattr(backup, "run_backup_once", tick)
    with pytest.raises(asyncio.CancelledError):
        await backup.run_backup_loop(object(), object())
    assert tick.await_count == 2
    # После сбоя база повторяет через _RETRY_SEC (не позже интервала).
    assert [call.args[0] for call in sleep.await_args_list] == [
        120, min(backup._RETRY_SEC, backup._INTERVAL_SEC)]
    assert_sanitized(caplog, "цикл упал")
    assert "OSError" in caplog.text
