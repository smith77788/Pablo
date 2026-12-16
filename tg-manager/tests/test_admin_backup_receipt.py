"""Exercise the /backup command against real receipt branches and fake transports."""
import ast
import asyncio
from pathlib import Path
from types import SimpleNamespace as N
from unittest.mock import AsyncMock

import pytest

from services import db_backup


@pytest.fixture
def command(monkeypatch):
    path = Path(__file__).resolve().parents[1] / "bot/handlers/admin.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    fn = next(node for node in tree.body
              if isinstance(node, ast.AsyncFunctionDef) and node.name == "cmd_backup")
    fn.decorator_list = []
    env = {
        "Message": object, "asyncpg": N(Pool=object), "_is_admin": lambda uid: uid == 101,
        "terminal_kb": lambda: None,
    }
    exec(compile(ast.Module(body=[fn], type_ignores=[]), str(path), "exec"), env)
    monkeypatch.setattr(db_backup, "backup_chat_id", lambda: -987650123)
    monkeypatch.setattr(db_backup, "_encrypt_enabled", lambda: False)
    monkeypatch.setattr(db_backup, "create_archive", AsyncMock(return_value=b"fixture"))
    monkeypatch.setattr(db_backup, "verify_payload", lambda *_args: None)
    return env[fn.name]


@pytest.mark.parametrize("telegram,s3,expected", [
    (True, "off", ("Telegram: приняты все части (2).",)),
    (True, "fail", ("Telegram: приняты все части (2).", "S3: копия не подтверждена.")),
    (True, "ok", ("Telegram: приняты все части (2).", "S3: копия подтверждена.")),
    (False, "ok", ("Telegram: доставка не подтверждена.", "S3: копия подтверждена.")),
    (False, "fail", ("Ни одна копия не подтверждена.",)),
])
def test_backup_reports_only_confirmed_destinations(command, monkeypatch, telegram, s3, expected):
    private = "fixture-private-provider-diagnostic"
    upload = (AsyncMock(side_effect=RuntimeError(private)) if s3 == "fail"
              else AsyncMock(return_value="fixture-key-private" if s3 == "ok" else None))
    send = AsyncMock(return_value=2) if telegram else AsyncMock(side_effect=RuntimeError(private))
    monkeypatch.setattr(db_backup, "upload_to_s3", upload)
    monkeypatch.setattr(db_backup, "send_backup", send)
    m = N(from_user=N(id=101), answer=AsyncMock())
    asyncio.run(command(m, object(), object()))
    assert m.answer.await_count == 2
    text = m.answer.await_args.args[0]
    assert all(line in text for line in expected)
    assert "-987650123" not in text and "fixture-key-private" not in text and private not in text
    assert ("приняты все части" in text) is telegram
    assert ("S3: копия подтверждена." in text) is (s3 == "ok")
    send.assert_awaited_once()
    upload.assert_awaited_once()


def test_non_admin_never_starts_backup(command):
    m = N(from_user=N(id=102), answer=AsyncMock())
    asyncio.run(command(m, object(), object()))
    m.answer.assert_not_awaited()
    db_backup.create_archive.assert_not_awaited()
