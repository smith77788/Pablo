"""Archive construction failures must not publish raw database details."""
import asyncio
import os
from unittest.mock import AsyncMock
from urllib.parse import urlsplit
from uuid import uuid4

import pytest
from services import db_backup as bk


@pytest.mark.asyncio
async def test_copy_privilege_failure_never_includes_table_name_or_uploads(monkeypatch, caplog):
    import asyncpg

    dsn = os.getenv("INFRAGRAM_TEST_DSN")
    if not dsn:
        pytest.skip("disposable PostgreSQL required")
    assert urlsplit(dsn).hostname in ("127.0.0.1", "localhost", "::1")
    tag = uuid4().hex
    database, role = f"backup_privacy_db_{tag}", f"backup_privacy_role_{tag}"
    secret_table = "private_marker_backup_table"
    upload, send = AsyncMock(), AsyncMock()
    monkeypatch.setattr(bk, "backup_chat_id", lambda: 1)
    monkeypatch.setattr(bk, "upload_to_s3", upload)
    monkeypatch.setattr(bk, "send_backup", send)
    admin = await asyncpg.connect(dsn)
    try:
        await admin.execute(f"CREATE ROLE {role} NOLOGIN")
        await admin.execute(f"CREATE DATABASE {database}")
        owner = await asyncpg.connect(dsn, database=database)
        try:
            await owner.execute(f"""
                CREATE TABLE public.{secret_table}(id int);
                GRANT USAGE ON SCHEMA public TO {role};
            """)
        finally:
            await owner.close()

        async def setup(conn):
            await conn.execute(f"SET ROLE {role}")

        async with asyncpg.create_pool(dsn, database=database, setup=setup, min_size=1, max_size=1) as pool:
            result = await bk.run_backup_once(pool, object())
        assert result["ok"] is False
        assert "42501" in result["error"]
        assert secret_table not in repr(result) and secret_table not in caplog.text
        assert "permission denied" not in caplog.text
        assert "SQLSTATE=42501" in caplog.text
        upload.assert_not_awaited()
        send.assert_not_awaited()
    finally:
        await admin.execute(f"DROP DATABASE IF EXISTS {database} WITH (FORCE)")
        await admin.execute(f"DROP ROLE IF EXISTS {role}")
        await admin.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("cancelled", [False, True])
async def test_other_archive_build_failure_is_bounded_and_cancellation_still_propagates(monkeypatch, caplog, cancelled):
    exception = asyncio.CancelledError if cancelled else RuntimeError("private_fixture_copy_message")
    monkeypatch.setattr(bk, "backup_chat_id", lambda: 1)
    monkeypatch.setattr(bk, "create_archive", AsyncMock(side_effect=exception))
    upload, send = AsyncMock(), AsyncMock()
    monkeypatch.setattr(bk, "upload_to_s3", upload)
    monkeypatch.setattr(bk, "send_backup", send)
    if cancelled:
        with pytest.raises(asyncio.CancelledError):
            await bk.run_backup_once(None, object())
    else:
        result = await bk.run_backup_once(None, object())
        assert result["ok"] is False
        assert "private_fixture_copy_message" not in caplog.text and "private_fixture_copy_message" not in repr(result)
        assert "SQLSTATE=нет" in caplog.text
    upload.assert_not_awaited()
    send.assert_not_awaited()
