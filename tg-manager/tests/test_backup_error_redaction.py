"""Backup failures must be diagnosable without exposing opaque input or transport text."""
from unittest.mock import AsyncMock, Mock

import pytest

from services import db_backup as backup


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("stage", "s3_key", "backup_saved", "category"),
    [
        ("encrypt", None, False, "шифрование:"),
        ("verify", None, False, "проверка архива:"),
        ("telegram", None, False, "отправка:"),
        ("telegram", "synthetic-key", True, "отправка:"),
    ],
)
async def test_backup_faults_keep_stage_and_confirmed_copy_without_raw_diagnostics(
    monkeypatch, caplog, stage, s3_key, backup_saved, category,
):
    private = "synthetic-opaque-provider-or-payload"
    failure = RuntimeError(private)
    create = AsyncMock(return_value=b"fixture")
    verify = Mock(side_effect=failure if stage == "verify" else None)
    encrypt = Mock(side_effect=failure if stage == "encrypt" else None)
    s3 = AsyncMock(return_value=s3_key)
    telegram = AsyncMock(side_effect=failure if stage == "telegram" else None)
    monkeypatch.setattr(backup, "backup_chat_id", lambda: 1)
    monkeypatch.setattr(backup, "create_archive", create)
    monkeypatch.setattr(backup, "_encrypt_enabled", lambda: stage == "encrypt")
    monkeypatch.setattr(backup, "encrypt_archive", encrypt)
    monkeypatch.setattr(backup, "verify_payload", verify)
    monkeypatch.setattr(backup, "upload_to_s3", s3)
    monkeypatch.setattr(backup, "send_backup", telegram)

    result = await backup.run_backup_once(object(), object())

    assert result["ok"] is backup_saved
    assert result["error"].startswith(category)
    assert result["size"] == len(b"fixture")
    assert private not in repr(result)
    assert private not in caplog.text
    assert all(record.exc_info is None for record in caplog.records)
    if stage in ("encrypt", "verify"):
        assert not result.get("verified")
        s3.assert_not_awaited()
        telegram.assert_not_awaited()
    else:
        assert result.get("verified") is True
        assert result.get("s3") == s3_key
        s3.assert_awaited_once()
        telegram.assert_awaited_once()
        assert "parts" not in result
