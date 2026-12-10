"""Observe the actual archive connection's aggregate sequence read permissions."""
import os
from contextlib import asynccontextmanager

import asyncpg
import pytest

from services import db_backup as bk
from tests.test_backup_drill_s3_and_owner_data import _create_test_login, _db, _drop, _fresh

needs_pg = pytest.mark.skipif(not os.getenv("INFRAGRAM_TEST_DSN"), reason="disposable PostgreSQL required")


@needs_pg
@pytest.mark.asyncio
async def test_archive_reports_missing_select_as_aggregate_without_disclosing_identifiers(caplog):
    from uuid import uuid4

    suffix = uuid4().hex
    db, role = "fixture_bk_db_" + suffix, "fixture_bk_login_" + suffix
    pool = await _fresh(db)
    role_created = False
    try:
        password = await _create_test_login(pool, role)
        role_created = True
        await pool.execute(f"""
            CREATE TABLE public.fixture_table(id int);
            INSERT INTO public.fixture_table VALUES(1);
            CREATE SEQUENCE public.fixture_counter_select;
            CREATE SEQUENCE public.fixture_counter_hidden;
            CREATE SCHEMA fixture_other;
            CREATE SEQUENCE fixture_other.fixture_ignore;
            GRANT SELECT ON public.fixture_table TO {role};
            GRANT SELECT ON public.fixture_counter_select TO {role};
        """)
        role_pool = await asyncpg.create_pool(_db(db), user=role, password=password, min_size=1, max_size=1)
        try:
            assert await role_pool.fetchval("SELECT current_user") == role
            with caplog.at_level("INFO", logger=bk.log.name), pytest.raises(RuntimeError, match="42501"):
                await bk.create_archive(role_pool, exclude=set())
            assert "backup sequence read preflight: total=2 unavailable=1" in caplog.text

            await pool.execute(f"GRANT SELECT ON public.fixture_counter_hidden TO {role}")
            with caplog.at_level("INFO", logger=bk.log.name):
                second = await bk.create_archive(role_pool, exclude=set())
            assert bk.parse_archive(second)[0]["sequences"] == {
                "fixture_counter_select": 1, "fixture_counter_hidden": 1,
            }
            assert "backup sequence read preflight: total=2 unavailable=0" in caplog.text

            await pool.execute(f"""
                REVOKE SELECT ON public.fixture_counter_hidden FROM {role};
                GRANT USAGE ON public.fixture_counter_hidden TO {role};
            """)
            caplog.clear()
            async with role_pool.acquire() as conn:
                async with conn.transaction(isolation="repeatable_read"):
                    with caplog.at_level("INFO", logger=bk.log.name):
                        await bk._log_sequence_read_preflight(conn)
            assert "backup sequence read preflight: total=2 unavailable=1" in caplog.text
            for private_identifier in ("fixture_counter", role, "fixture_other"):
                assert private_identifier not in caplog.text
        finally:
            await role_pool.close()
    finally:
        await pool.close()
        await _drop(db)
        if role_created:
            admin = await asyncpg.connect(os.environ["INFRAGRAM_TEST_DSN"])
            try:
                await admin.execute(f"DROP ROLE {role}")
            finally:
                await admin.close()


@needs_pg
@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["sql_error", "timeout"])
async def test_archive_can_continue_after_preflight_has_a_real_postgresql_error(caplog, failure):
    db = f"backup_perm_failure_{failure}"
    pool = await _fresh(db)
    queries = []

    class FailingDiagnostic:
        def __init__(self, conn):
            self.conn = conn

        def __getattr__(self, name):
            return getattr(self.conn, name)

        async def fetchrow(self, sql, *args, **kwargs):
            if "has_sequence_privilege" in sql and "unavailable" in sql:
                assert kwargs["timeout"] == 3.0
                queries.append(True)
                if failure == "timeout":
                    await self.conn.fetchrow("SELECT pg_sleep(0.2)", timeout=0.02)
                else:
                    await self.conn.execute("SELECT 1 / 0")  # server aborts the inner transaction
            return await self.conn.fetchrow(sql, *args, **kwargs)

    class WrappedPool:
        @asynccontextmanager
        async def acquire(self):
            async with pool.acquire() as conn:
                yield FailingDiagnostic(conn)

    try:
        await pool.execute("""
            CREATE TABLE fixture_table(id int);
            INSERT INTO fixture_table VALUES(1);
            CREATE SEQUENCE public.fixture_counter;
        """)
        blob = await bk.create_archive(WrappedPool(), exclude=set())
        manifest, tables = bk.parse_archive(blob)
        assert queries == [True]
        assert manifest["sequences"] == {"fixture_counter": 1}
        assert tables["fixture_table"] == b"id\n1\n"
        expected = "TimeoutError" if failure == "timeout" else "DivisionByZeroError"
        assert f"backup sequence read preflight failed: error_type={expected}" in caplog.text
        assert "division by zero" not in caplog.text
    finally:
        await pool.close()
        await _drop(db)
