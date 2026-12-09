"""Sequence state is required for a usable archive, including under a reader role."""
from __future__ import annotations

import asyncio
import os
from uuid import uuid4
from unittest.mock import AsyncMock

import pytest

from services import db_backup as bk

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(not DSN, reason="requires disposable PostgreSQL")


@pytest.mark.parametrize("sequence_usage", [False, True], ids=["invisible", "usage-only"])
def test_unreadable_sequence_blocks_archive_until_select_is_restored(monkeypatch, caplog, sequence_usage):
    import asyncpg

    fake_sends = []

    class Bot:
        async def send_document(self, *args, **kwargs):
            fake_sends.append("telegram")

    async def no_s3(*args, **kwargs):
        fake_sends.append("s3")
        raise AssertionError("external delivery must not start")

    monkeypatch.setenv("DB_BACKUP_KEY", "synthetic-sequence-fixture-key")
    monkeypatch.setenv("DB_BACKUP_ENCRYPT", "1")
    monkeypatch.setattr(bk, "backup_chat_id", lambda: 1)
    monkeypatch.setattr(bk, "upload_to_s3", no_s3)

    async def run():
        suffix = uuid4().hex
        db = f"bkp_seq_{suffix}"
        role = f"bkp_reader_{suffix}"
        admin = await asyncpg.connect(DSN)
        try:
            await admin.execute(f"CREATE ROLE {role} NOLOGIN")
            await admin.execute(f"CREATE DATABASE {db}")
            owner_pool = await asyncpg.create_pool(DSN, database=db)
            try:
                async with owner_pool.acquire() as conn:
                    await conn.execute(f"""
                        CREATE SEQUENCE public."Work""Counter" START WITH 17;
                        ALTER SEQUENCE public."Work""Counter" RESTART WITH 42;
                        CREATE SEQUENCE public.audit_counter START WITH 100;
                        SELECT nextval('public.audit_counter');
                        CREATE TABLE public.work (
                            id bigint PRIMARY KEY DEFAULT nextval('public."Work""Counter"'),
                            note text NOT NULL
                        );
                        INSERT INTO public.work(id, note) VALUES (9, 'fixture');
                        GRANT USAGE ON SCHEMA public TO {role};
                        GRANT SELECT ON public.work TO {role};
                        GRANT SELECT ON SEQUENCE public.audit_counter TO {role};
                    """)
                    if sequence_usage:
                        await conn.execute(f'GRANT USAGE ON SEQUENCE public."Work""Counter" TO {role}')

                async def setup(conn):
                    await conn.execute(f"SET ROLE {role}")

                async with asyncpg.create_pool(DSN, database=db, setup=setup) as reader:
                    async with reader.acquire() as conn:
                        visible = await conn.fetchval(
                            "SELECT EXISTS (SELECT FROM information_schema.sequences "
                            "WHERE sequence_schema='public' AND sequence_name=$1)", 'Work"Counter')
                        assert visible == sequence_usage
                    result = await bk.run_backup_once(reader, Bot())
                    assert result == {
                        "ok": False,
                        "error": 'дамп: недостаточно прав SELECT для чтения последовательности (42501)',
                    }
                    assert fake_sends == []
                    assert 'Work"Counter' not in caplog.text and "permission denied" not in caplog.text
                    assert "SQLSTATE=42501" in caplog.text
                    async with reader.acquire() as conn:
                        assert await conn.fetchval("SELECT count(*) FROM work") == 1

                    async with owner_pool.acquire() as conn:
                        await conn.execute(f'GRANT SELECT ON SEQUENCE public."Work""Counter" TO {role}')
                    archive = await bk.create_archive(reader, exclude=set())

                manifest, _ = bk.parse_archive(archive)
                assert manifest["sequences"] == {'Work"Counter': 42, "audit_counter": 100}
                assert manifest["sequence_is_called"] == {'Work"Counter': False, "audit_counter": True}
                async with owner_pool.acquire() as conn:
                    await conn.execute("""
                        SELECT setval('public."Work""Counter"', 99, true);
                        SELECT setval('public.audit_counter', 199, false);
                        UPDATE public.work SET note = 'overwritten';
                    """)
                report = await bk.restore_archive(owner_pool, archive)
                assert report["restored"] == ["work"]
                async with owner_pool.acquire() as conn:
                    assert await conn.fetchval("SELECT note FROM work WHERE id=9") == "fixture"
                    assert await conn.fetchval(
                        "INSERT INTO work(note) VALUES ('after restore') RETURNING id"
                    ) == 42
                    assert await conn.fetchval("SELECT nextval('public.audit_counter')") == 101
            finally:
                await owner_pool.close()
        finally:
            try:
                await admin.execute(f"DROP DATABASE IF EXISTS {db} WITH (FORCE)")
                await admin.execute(f"DROP ROLE IF EXISTS {role}")
            finally:
                await admin.close()

    asyncio.run(run())


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["catalog", "read", "missing"])
async def test_sequence_errors_are_reported_without_names_or_raw_postgres_details(monkeypatch, caplog, failure):
    import asyncpg

    conn = AsyncMock()
    conn.fetch.return_value = [{"sequence_name": "private_fixture_counter"}]
    conn.fetchrow.return_value = None
    if failure == "catalog":
        conn.fetch.side_effect = asyncpg.UndefinedTableError("private_fixture_detail")
    elif failure == "read":
        conn.fetchrow.side_effect = asyncpg.UndefinedTableError("private_fixture_detail")

    async def archive(_pool):
        await bk._dump_sequences(conn)
        raise AssertionError("incomplete counter must abort")

    s3, send = AsyncMock(), AsyncMock()
    monkeypatch.setattr(bk, "backup_chat_id", lambda: 1)
    monkeypatch.setattr(bk, "create_archive", archive)
    monkeypatch.setattr(bk, "upload_to_s3", s3)
    monkeypatch.setattr(bk, "send_backup", send)
    rep = await bk.run_backup_once(None, object())
    assert rep["ok"] is False
    assert "последовательност" in rep["error"]
    assert "private_fixture" not in caplog.text and "private_fixture" not in repr(rep)
    assert f"SQLSTATE={'нет' if failure == 'missing' else '42P01'}" in caplog.text
    s3.assert_not_awaited()
    send.assert_not_awaited()


@pytest.mark.asyncio
async def test_cancellation_during_sequence_read_remains_cancellation():
    conn = AsyncMock()
    conn.fetch.return_value = [{"sequence_name": "cancelled_fixture_counter"}]
    conn.fetchrow.side_effect = asyncio.CancelledError
    with pytest.raises(asyncio.CancelledError):
        await bk._dump_sequences(conn)
