"""Startup refuses a build whose migration files differ from schema_checksums.txt.

The ratchet test (test_migrations_are_frozen) keeps such a build out of CI. A
build made around CI would still start, skip the edited file on the live
database and apply the new text on a fresh one: the schemas drift apart
silently. The startup check stops it before any connection or migration, with
a message that says which files and what to do.
"""
from __future__ import annotations

import asyncio
import logging

import pytest

from database import migration_manifest as mm


def _build(tmp_path, files: dict[str, str], locked: dict[str, str] | None = None):
    for name, sql in files.items():
        (tmp_path / name).write_text(sql, encoding="utf-8")
    (tmp_path / "database").mkdir(exist_ok=True)
    if locked is not None:
        lines = [f"{mm.migration_checksum(sql)}  {name}" for name, sql in locked.items()]
        (tmp_path / mm.MANIFEST_NAME).write_text("# manifest\n" + "\n".join(lines) + "\n",
                                                encoding="utf-8")
    return str(tmp_path)


A = "CREATE TABLE IF NOT EXISTS a (id int);"
B = "ALTER TABLE a ADD COLUMN IF NOT EXISTS b text;"


def test_the_repository_build_passes_the_check():
    report = mm.check_shipped_migrations()
    assert report is not None, "манифест должен ехать в сборке вместе с файлами схемы"
    assert report["checked"] > 200
    assert report["changed"] == report["missing"] == report["unlocked"] == []


def test_matching_build_passes(tmp_path):
    root = _build(tmp_path, {"schema.sql": A, "schema_v2.sql": B},
                  {"schema.sql": A, "schema_v2.sql": B})
    assert mm.check_shipped_migrations(root) == {
        "checked": 2, "changed": [], "missing": [], "unlocked": []}


@pytest.mark.parametrize("files, locked, key, name", [
    ({"schema.sql": A, "schema_v2.sql": B + " -- правка"},
     {"schema.sql": A, "schema_v2.sql": B}, "changed", "schema_v2.sql"),
    ({"schema.sql": A}, {"schema.sql": A, "schema_v2.sql": B}, "missing", "schema_v2.sql"),
    ({"schema.sql": A, "schema_v3.sql": B}, {"schema.sql": A}, "unlocked", "schema_v3.sql"),
])
def test_mismatch_stops_the_start_and_says_what_to_do(tmp_path, monkeypatch, files, locked, key, name):
    monkeypatch.delenv("SCHEMA_CHECKSUMS_CHECK", raising=False)
    root = _build(tmp_path, files, locked)
    assert mm.manifest_mismatch(root)[key] == [name]
    with pytest.raises(mm.MigrationManifestMismatch) as info:
        mm.check_shipped_migrations(root)
    text = str(info.value)
    assert name in text
    assert "lock_migrations.py" in text and "SCHEMA_CHECKSUMS_CHECK=warn" in text


def test_trailing_whitespace_is_not_a_change(tmp_path):
    root = _build(tmp_path, {"schema.sql": "\n" + A + "\n\n"}, {"schema.sql": A})
    assert mm.check_shipped_migrations(root)["changed"] == []


def test_warn_mode_logs_and_lets_the_start_go_on(tmp_path, monkeypatch, caplog):
    monkeypatch.setenv("SCHEMA_CHECKSUMS_CHECK", "warn")
    root = _build(tmp_path, {"schema.sql": A + " -- правка"}, {"schema.sql": A})
    with caplog.at_level(logging.ERROR, logger=mm.__name__):
        report = mm.check_shipped_migrations(root)
    assert report["changed"] == ["schema.sql"]
    assert any("schema.sql" in r.getMessage() for r in caplog.records)


def test_build_without_manifest_starts_with_a_warning(tmp_path, caplog):
    root = _build(tmp_path, {"schema.sql": A})
    with caplog.at_level(logging.WARNING, logger=mm.__name__):
        assert mm.check_shipped_migrations(root) is None
    assert any(mm.MANIFEST_NAME in r.getMessage() for r in caplog.records)


def test_long_lists_are_cut_in_the_message():
    report = {"changed": [f"schema_v{i}.sql" for i in range(15)], "missing": [], "unlocked": []}
    text = mm.describe_mismatch(report)
    assert "schema_v9.sql" in text and "schema_v10.sql" not in text
    assert "и ещё 5" in text


def test_startup_refuses_before_connecting_and_without_retries(tmp_path, monkeypatch):
    import main

    monkeypatch.delenv("SCHEMA_CHECKSUMS_CHECK", raising=False)
    root = _build(tmp_path, {"schema.sql": A + " -- правка"}, {"schema.sql": A})
    real = mm.check_shipped_migrations
    monkeypatch.setattr(mm, "check_shipped_migrations", lambda: real(root))
    calls = []

    async def _create_pool():
        calls.append("pool")

    async def _sleep(_delay):
        calls.append("sleep")

    monkeypatch.setattr(main, "create_pool", _create_pool)
    monkeypatch.setattr(main.asyncio, "sleep", _sleep)
    with pytest.raises(mm.MigrationManifestMismatch):
        asyncio.run(main._create_pool_resilient())
    assert calls == [], "до базы и повторов дело дойти не должно"
