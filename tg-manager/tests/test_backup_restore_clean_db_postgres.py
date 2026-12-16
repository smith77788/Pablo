"""Disaster recovery end to end: a backup taken on one database comes back on a clean one.

The other restore tests load the archive into the database it was taken from,
or into a hand-made schema. This one follows the real recovery path after the
database is lost:

  1. a fresh database is migrated by the app itself (``db.create_pool``);
  2. an account is added through the normal write path, so its session is
     stored encrypted;
  3. the regular archive is taken and encrypted, exactly as the backup loop
     sends it, and the source database is dropped;
  4. a second fresh database is migrated by the app, the archive is decrypted
     and restored into it;
  5. the app starts again on the restored database: migrations apply nothing
     new and fail nothing, the session reads back with the same key, and new
     rows do not collide with restored ids.

With a different vault key the session does not open and the encrypted
archive is refused outright, so "same key" is a requirement, not an accident.
"""
from __future__ import annotations

import os
from contextlib import asynccontextmanager
from urllib.parse import urlsplit, urlunsplit
from uuid import uuid4

import asyncpg
import pytest
from database import db
from services import db_backup as bk
from services import token_vault as tv

DSN = os.getenv("INFRAGRAM_TEST_DSN")
pytestmark = [pytest.mark.asyncio, pytest.mark.skipif(not DSN, reason="requires disposable PostgreSQL")]

OWNER = 990_771
SESSION = "1BVtsOK8Bu0restore-drill-synthetic-session-string-never-used"


def _local_dsn(name: str) -> str:
    uri = urlsplit(DSN)
    assert uri.scheme in {"postgres", "postgresql"}
    assert uri.hostname in {"127.0.0.1", "::1", "localhost"} and not uri.query and not uri.fragment
    return urlunsplit((uri.scheme, uri.netloc, "/" + name, "", ""))


async def _start_app(dsn: str) -> asyncpg.Pool:
    """Open the pool the way the app does at startup, migrations included."""
    original = db.DATABASE_URL
    try:
        db.DATABASE_URL = dsn
        return await db.create_pool()
    finally:
        db.DATABASE_URL = original


@asynccontextmanager
async def _fresh_databases(*prefixes: str):
    admin = await asyncpg.connect(DSN)
    names: list[str] = []
    try:
        for prefix in prefixes:
            name = f"{prefix}_{uuid4().hex}"
            await admin.execute(f"CREATE DATABASE {name}")
            names.append(name)
        yield names
    finally:
        try:
            for name in names:
                await admin.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")
        finally:
            await admin.close()


async def _migration_log(pool) -> dict[str, str]:
    rows = await pool.fetch("SELECT filename, status FROM schema_migrations")
    return {r["filename"]: r["status"] for r in rows}


async def _backup_of_source(source_dsn: str) -> tuple[bytes, int]:
    pool = await _start_app(source_dsn)
    try:
        acc_id, created, _ = await db.upsert_tg_account(
            pool, OWNER, "+70000000771", SESSION, 771_001, "Восстановление", "restore_drill")
        assert created
        stored = await pool.fetchval("SELECT session_str FROM tg_accounts WHERE id=$1", acc_id)
        assert stored != SESSION, "сессия должна лежать в базе зашифрованной"
        archive = await bk.create_archive(pool)
    finally:
        await pool.close()
    payload = bk.encrypt_archive(archive)
    assert bk.is_encrypted_archive(payload)
    assert SESSION.encode() not in payload
    return payload, acc_id


async def test_backup_restores_into_a_clean_database_and_the_app_starts_on_it():
    async with _fresh_databases("dr_source", "dr_target") as (source, target):
        source_dsn, target_dsn = _local_dsn(source), _local_dsn(target)
        payload, acc_id = await _backup_of_source(source_dsn)

        # The source is gone; only the encrypted archive is left.
        admin = await asyncpg.connect(DSN)
        try:
            await admin.execute(f"DROP DATABASE {source} WITH (FORCE)")
        finally:
            await admin.close()

        pool = await _start_app(target_dsn)
        try:
            before = await _migration_log(pool)
            assert before, "свежая база должна быть размечена миграциями"
            report = await bk.restore_archive(pool, bk.decrypt_archive(payload))
            assert "tg_accounts" in report["restored"]
            assert report["rows"] >= 1
        finally:
            await pool.close()

        # The app starts again on the restored database.
        pool = await _start_app(target_dsn)
        try:
            assert await _migration_log(pool) == before, (
                "повторный старт на восстановленной базе не должен ни накатывать, "
                "ни ронять миграции")
            row = await db.get_tg_account(pool, acc_id, OWNER)
            assert row is not None, "аккаунт должен вернуться под тем же id и владельцем"
            assert row["session_str"] != SESSION
            assert tv.decrypt_token(row["session_str"]) == SESSION
            assert row["session_fp"] == tv.session_fingerprint(SESSION)
            assert row["tg_user_id"] == 771_001

            # Re-adding the same account finds the restored row instead of a duplicate.
            again, created, _ = await db.upsert_tg_account(
                pool, OWNER, "+70000000771", SESSION, 771_001, "Восстановление", "restore_drill")
            assert (again, created) == (acc_id, False)

            # Restored sequences: a new account does not reuse the restored id.
            new_id, created, _ = await db.upsert_tg_account(
                pool, OWNER, "+70000000772", SESSION + "-2", 771_002, "Новый", "restore_new")
            assert created and new_id > acc_id
        finally:
            await pool.close()


async def test_restored_sessions_need_the_same_key(monkeypatch):
    for name in ("DB_BACKUP_KEY", "TOKEN_ENCRYPTION_KEYS_PREVIOUS", "MANAGER_BOT_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    async with _fresh_databases("dr_key_source", "dr_key_target") as (source, target):
        payload, acc_id = await _backup_of_source(_local_dsn(source))
        archive = bk.decrypt_archive(payload)

        pool = await _start_app(_local_dsn(target))
        try:
            await bk.restore_archive(pool, archive)
            stored = await pool.fetchval("SELECT session_str FROM tg_accounts WHERE id=$1", acc_id)
        finally:
            await pool.close()

        monkeypatch.setenv("TOKEN_ENCRYPTION_KEY", "another-key-" + uuid4().hex)
        assert tv.decrypt_token(stored) != SESSION
        with pytest.raises(ValueError):
            bk.decrypt_archive(payload)
