"""The read-only vault check must examine rows even with only the current key."""
import os
import sys
from urllib.parse import urlsplit
from uuid import uuid4

import asyncpg
import pytest

from deploy.scripts import rotate_vault_key as tool


def current_key_only(monkeypatch):
    from services import kms_provider

    monkeypatch.setattr(kms_provider, "is_configured", lambda: False)
    monkeypatch.setenv("TOKEN_ENCRYPTION_KEY", "synthetic-current-only-vault-fixture-no-secret")
    monkeypatch.delenv("TOKEN_ENCRYPTION_KEYS_PREVIOUS", raising=False)
    monkeypatch.delenv("MANAGER_BOT_TOKEN", raising=False)


@pytest.mark.asyncio
async def test_dry_run_scoped_current_only_reads_and_reports_without_writes(monkeypatch, capsys):
    from services.token_vault import encrypt_token

    dsn = os.environ.get("INFRAGRAM_TEST_DSN")
    if not dsn:
        pytest.skip("requires disposable PostgreSQL")
    parsed = urlsplit(dsn)
    assert parsed.hostname == "127.0.0.1" and not parsed.query and not parsed.fragment
    current_key_only(monkeypatch)
    monkeypatch.setenv("DATABASE_URL", dsn)
    only = "vault_fixture_" + uuid4().hex
    monkeypatch.setattr(sys, "argv", ["tool", "--only", only])
    sample = encrypt_token("fixture-cleartext-private")
    invalid = "ENC:not-a-valid-fixture-envelope"
    db = await asyncpg.connect(dsn)
    real_rotate = tool.rotate_column
    checked = []

    async def observing(conn, table, column, **opts):
        assert await conn.fetchval("SHOW transaction_read_only") == "on"
        assert opts["apply"] is False
        checked.append((table, column))
        return await real_rotate(conn, table, column, **opts)

    monkeypatch.setattr(tool, "rotate_column", observing)
    try:
        await db.execute(f"CREATE TABLE {only}(id int, value text)")
        await db.executemany(f"INSERT INTO {only} VALUES($1,$2)", [(1, sample), (2, invalid)])
        assert await tool.main() == 0
        assert checked == [(only, "value")]
        output = capsys.readouterr().out
        assert "=== DRY-RUN === колонок к проверке: 1" in output
        assert "нечитаемых ни одним ключом 1" in output
        assert all(s not in output for s in [sample, invalid, "fixture-cleartext-private", dsn])
        assert [row["value"] for row in await db.fetch(f"SELECT value FROM {only} ORDER BY id")] == [sample, invalid]
        monkeypatch.setattr(sys, "argv", ["tool", "--only", only + "," + only + "_missing"])
        assert await tool.main() == 2
        output = capsys.readouterr().out
        assert "Проверка не выполнена" in output and "Итого" not in output
        assert checked == [(only, "value")]
    finally:
        await db.execute(f"DROP TABLE IF EXISTS {only}")
        await db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("options,expected", [(["--apply"], 0), ([], 2)])
async def test_no_previous_key_does_not_start_an_unscoped_scan(monkeypatch, capsys, options, expected):
    current_key_only(monkeypatch)
    monkeypatch.setenv("DATABASE_URL", "postgresql://postgres@127.0.0.1:9/never-connect")
    monkeypatch.setattr(sys, "argv", ["tool", *options])

    async def refuse(*args, **kwargs):
        raise AssertionError("this mode must not connect")

    monkeypatch.setattr(asyncpg, "connect", refuse)
    assert await tool.main() == expected
    actual = capsys.readouterr().out
    assert ("перешифровывать нечего" if expected == 0 else "Проверка не выполнена") in actual


@pytest.mark.asyncio
@pytest.mark.parametrize("fallback", ["previous", "manager", "kms"])
async def test_dry_run_without_current_key_is_not_reported_as_unreadable_data(monkeypatch, capsys, fallback):
    from services import kms_provider

    current_key_only(monkeypatch)
    monkeypatch.delenv("TOKEN_ENCRYPTION_KEY")
    monkeypatch.setenv("DATABASE_URL", "postgresql://postgres@127.0.0.1:9/never-connect")
    monkeypatch.setattr(sys, "argv", ["tool", "--only", "tg_accounts"])
    if fallback == "previous":
        monkeypatch.setenv("TOKEN_ENCRYPTION_KEYS_PREVIOUS", "synthetic-previous")
    if fallback == "manager":
        monkeypatch.setenv("MANAGER_BOT_TOKEN", "1:synthetic-manager")
    if fallback == "kms":
        monkeypatch.setattr(kms_provider, "is_configured", lambda: True)

    async def refuse(*args, **kwargs):
        raise AssertionError("missing key must fail before connecting")

    monkeypatch.setattr(asyncpg, "connect", refuse)
    assert await tool.main() == 2
    output = capsys.readouterr().out
    assert "не настроен TOKEN_ENCRYPTION_KEY" in output and "Итого" not in output
