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

The first run of this test found that a real restore always failed:
``content_performance.engagement_rate`` is a generated column, the archive
carried it (``SELECT *``), and PostgreSQL refuses COPY into it. The drill
copies into ``LIKE`` temp tables, where the column is plain, so it passed.
Archives now leave generated columns out, and archives taken before that
still restore.
"""
from __future__ import annotations

import io
import json
import os
import tarfile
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
    """Prepare the same schema as startup, without connecting dispatchers."""
    from services.mini_app_api import apply_inline_migrations
    original = db.DATABASE_URL
    try:
        db.DATABASE_URL = dsn
        pool = await db.create_pool()
    finally:
        db.DATABASE_URL = original
    try:
        report = await apply_inline_migrations(pool)
        assert report["failed"] == 0, report
    except BaseException:
        await pool.close()
        raise
    return pool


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
        await pool.execute(
            "INSERT INTO content_performance(bot_id, content_type, views, reactions, forwards) "
            "VALUES (771, '', 10, 2, 3), (772, NULL, 0, 0, 0)")
        stored = await pool.fetchval("SELECT session_str FROM tg_accounts WHERE id=$1", acc_id)
        assert stored != SESSION, "сессия должна лежать в базе зашифрованной"
        op_id = await pool.fetchval(
            "INSERT INTO operation_queue(owner_id,op_type,status,done_items) "
            "VALUES ($1,'mass_publish','running',1) RETURNING id", OWNER)
        await pool.execute(
            "INSERT INTO operation_audit(owner_id,operation_id,account_id,action,result) "
            "VALUES ($1,$2,$3,'post','ok')", OWNER, op_id, acc_id)
        await pool.execute(
            "INSERT INTO operation_log(op_id,step_num,target,status,message) "
            "VALUES ($1,1,'9001','error','synthetic target failure')", op_id)
        campaign_id = await pool.fetchval(
            "INSERT INTO dm_campaigns(owner_id,name,text_template,status) "
            "VALUES ($1,'synthetic','never sent','done') RETURNING id", OWNER)
        await pool.execute(
            "INSERT INTO dm_campaign_log(campaign_id,account_id,tg_user_id,status) "
            "VALUES ($1,$2,5001,'sent'),($1,$2,5002,'unconfirmed')", campaign_id, acc_id)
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
            archive = bk.decrypt_archive(payload)
            drill = await bk.restore_drill(pool, archive)
            assert drill["ok"], drill
            assert drill["missing_fleet_budget_ledgers"] == []
            report = await bk.restore_archive(pool, archive)
            assert set(report["restored"]) >= {"operation_audit", "dm_campaign_log", "operation_log"}
            # Bootstrap can also seed queued maintenance rows. Check the exact
            # fixture operation below, and ensure no runnable row escaped hold.
            assert report["execution_hold"]["operation_queue"] >= 1
            assert not await pool.fetchval(
                """SELECT EXISTS(SELECT 1 FROM operation_queue
                   WHERE status IN ('pending','running','scheduled','paused','waiting_approval'))""")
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
            op = await pool.fetchrow(
                "SELECT id,status,done_items,journal_pruned FROM operation_queue WHERE owner_id=$1 AND op_type='mass_publish'", OWNER)
            assert (op["status"], op["done_items"], op["journal_pruned"]) == ("failed", 1, False)
            assert await pool.fetchval(
                "SELECT message FROM operation_log WHERE op_id=$1 AND step_num=1", op["id"]
            ) == "synthetic target failure"
            from services import account_budget
            assert await account_budget.filter_within_budget(pool, [acc_id], limit=1) == ([], [acc_id])
            assert [tuple(log) for log in await pool.fetch(
                "SELECT tg_user_id,status FROM dm_campaign_log WHERE account_id=$1 ORDER BY tg_user_id",
                acc_id)] == [(5001, "sent"), (5002, "unconfirmed")]

            perf = await pool.fetch(
                "SELECT bot_id, content_type, engagement_rate FROM content_performance ORDER BY bot_id")
            assert [tuple(r) for r in perf] == [(771, "", 0.5), (772, None, 0.0)], (
                "пустая строка и NULL не должны смешаться, вычисляемый столбец пересчитывает база")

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


def _pack(manifest: dict, tables: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, raw in tables.items():
            info = tarfile.TarInfo(name=f"data/{name}.csv")
            info.size = len(raw)
            tar.addfile(info, io.BytesIO(raw))
        mbytes = json.dumps(manifest).encode("utf-8")
        info = tarfile.TarInfo(name="manifest.json")
        info.size = len(mbytes)
        tar.addfile(info, io.BytesIO(mbytes))
    return buf.getvalue()


async def test_generated_columns_are_left_out_and_older_archives_still_restore():
    async with _fresh_databases("dr_gen_source", "dr_gen_target") as (source, target):
        pool = await _start_app(_local_dsn(source))
        try:
            await pool.execute(
                "INSERT INTO content_performance(bot_id, content_type, views, reactions, forwards) "
                "VALUES (881, '', 4, 1, 1), (882, NULL, 0, 0, 0)")
            manifest, tables = bk.parse_archive(await bk.create_archive(pool))
            header = tables["content_performance"].split(b"\n", 1)[0]
            assert b"engagement_rate" not in header, "вычисляемый столбец не должен попадать в архив"
            # An archive taken before the fix: the same table dumped with SELECT *.
            legacy = io.BytesIO()
            async with pool.acquire() as conn:
                await conn.copy_from_query(
                    "SELECT * FROM content_performance", output=legacy, format="csv", header=True)
        finally:
            await pool.close()
        assert b"engagement_rate" in legacy.getvalue().split(b"\n", 1)[0]
        old_archive = _pack(manifest, {**tables, "content_performance": legacy.getvalue()})

        pool = await _start_app(_local_dsn(target))
        try:
            drill = await bk.restore_drill(pool, old_archive)
            assert not drill["mismatched"] and not drill["skipped"], drill
            report = await bk.restore_archive(pool, old_archive)
            assert "content_performance" in report["restored"]
            perf = await pool.fetch(
                "SELECT bot_id, content_type, engagement_rate FROM content_performance ORDER BY bot_id")
            assert [tuple(r) for r in perf] == [(881, "", 0.5), (882, None, 0.0)]
            restored_max = await pool.fetchval("SELECT max(id) FROM content_performance")
            new_id = await pool.fetchval(
                "INSERT INTO content_performance(bot_id) VALUES (883) RETURNING id")
            assert new_id > restored_max, "счётчик id должен идти после восстановленных строк"
        finally:
            await pool.close()
