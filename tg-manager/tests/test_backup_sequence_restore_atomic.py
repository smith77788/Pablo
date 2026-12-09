"""Actual restore, on a dedicated synthetic database per scenario."""
from __future__ import annotations

import asyncio
import io
import json
import os
import tarfile
from contextlib import asynccontextmanager
from uuid import uuid4

import pytest

import asyncpg

from services import db_backup as bk

DSN = os.getenv("INFRAGRAM_TEST_DSN")
pytestmark = [pytest.mark.asyncio, pytest.mark.skipif(not DSN, reason="requires disposable PostgreSQL")]


@asynccontextmanager
async def _isolated_database():
    name = "bkp_restore_atomic_" + uuid4().hex
    admin = await asyncpg.connect(DSN)
    try:
        await admin.execute(f"CREATE DATABASE {name}")
        async with asyncpg.create_pool(DSN, database=name, min_size=1, max_size=2) as pool:
            yield pool
    finally:
        try:
            await admin.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")
        finally:
            await admin.close()


@pytest.mark.parametrize("fault", ["missing", "range", "wrong_kind", "last_statement"])
async def test_failure_rolls_back_tables_and_every_touched_sequence(fault, monkeypatch):
    async with _isolated_database() as pool:
        async with pool.acquire() as conn:
            await conn.execute("""
                CREATE SEQUENCE public.first_seq;
                CREATE SEQUENCE public.last_seq MAXVALUE 100;
                CREATE TABLE public.restore_rows(id integer PRIMARY KEY, note text NOT NULL);
                INSERT INTO public.restore_rows VALUES (1, 'from archive');
                SELECT setval('public.first_seq', 42, true);
                SELECT setval('public.last_seq', 51, true);
            """)
        archive = await bk.create_archive(pool, exclude=set())
        manifest, _ = bk.parse_archive(archive)
        assert list(manifest["sequences"]) == ["first_seq", "last_seq"]

        async with pool.acquire() as conn:
            await conn.execute("""
                UPDATE public.restore_rows SET note='before restore';
                SELECT setval('public.first_seq', 21, false);
                SELECT setval('public.last_seq', 8, true);
            """)
            if fault == "missing":
                await conn.execute("DROP SEQUENCE public.last_seq")
            elif fault == "range":
                await conn.execute("ALTER SEQUENCE public.last_seq MAXVALUE 10")
            elif fault == "wrong_kind":
                await conn.execute("DROP SEQUENCE public.last_seq; CREATE TABLE public.last_seq (x integer)")

        if fault == "last_statement":
            # Real PostgreSQL failure *after* both sequence writes, but before commit.
            original = asyncpg.Connection.execute

            async def failing_execute(conn, sql, *args, **kwargs):
                result = await original(conn, sql, *args, **kwargs)
                if "SELECT setval(" in sql and args and args[0] == 'public."last_seq"':
                    await original(conn, "SELECT 1 / 0")
                return result

            monkeypatch.setattr(asyncpg.Connection, "execute", failing_execute)

        error = None
        try:
            await bk.restore_archive(pool, archive)
        except Exception as exc:
            error = exc

        observer = await asyncpg.connect(DSN, database=await pool.fetchval("SELECT current_database()"))
        try:
            state = await observer.fetchrow("SELECT last_value, is_called FROM public.first_seq")
            assert tuple(state) == (21, False), "an earlier counter changed despite the failed restore"
            assert await observer.fetchval("SELECT note FROM public.restore_rows WHERE id=1") == "before restore"
            if fault in {"range", "last_statement"}:
                state = await observer.fetchrow("SELECT last_value, is_called FROM public.last_seq")
                assert tuple(state) == (8, True)
        finally:
            await observer.close()
        expected = {
            "missing": asyncpg.UndefinedTableError,
            "range": asyncpg.InvalidParameterValueError,
            "wrong_kind": asyncpg.WrongObjectTypeError,
            "last_statement": asyncpg.DivisionByZeroError,
        }
        assert isinstance(error, expected[fault]), "restore must report the primary sequence error"


async def test_exact_called_flag_and_value_for_cached_descending_sequence():
    async with _isolated_database() as pool:
        await pool.execute("""
            CREATE SEQUENCE public."Ticket""No"
                MINVALUE 19 MAXVALUE 1000 INCREMENT BY -7 CACHE 4 START WITH 103;
            CREATE SEQUENCE public.unused_seq MINVALUE 1 MAXVALUE 100 START WITH 37;
            CREATE SEQUENCE public.exhausted_seq MINVALUE 1 MAXVALUE 90 START WITH 90;
            CREATE TABLE public.restore_rows(id integer PRIMARY KEY);
            INSERT INTO public.restore_rows VALUES (1);
            SELECT setval('public."Ticket""No"', 103, true);
            SELECT setval('public.exhausted_seq', 90, true);
        """)
        archive = await bk.create_archive(pool, exclude=set())
        await pool.execute("""
            SELECT setval('public."Ticket""No"', 89, false);
            SELECT setval('public.unused_seq', 65, true);
            SELECT setval('public.exhausted_seq', 60, false);
        """)
        assert await bk.restore_archive(pool, archive) == {
            "restored": ["restore_rows"], "skipped": [], "rows": 1
        }
        async with pool.acquire() as observer:
            assert tuple(await observer.fetchrow(
                'SELECT last_value, is_called FROM public."Ticket""No"'
            )) == (103, True)
            assert tuple(await observer.fetchrow(
                "SELECT last_value, is_called FROM public.unused_seq"
            )) == (37, False)
            assert tuple(await observer.fetchrow(
                "SELECT last_value, is_called FROM public.exhausted_seq"
            )) == (90, True)
            assert await observer.fetchval("SELECT nextval($1)", 'public."Ticket""No"') == 96
            assert await observer.fetchval("SELECT nextval('public.unused_seq')") == 37
            with pytest.raises(asyncpg.SequenceGeneratorLimitExceededError):
                await observer.fetchval("SELECT nextval('public.exhausted_seq')")


async def test_cancelled_restore_does_not_commit_counters_or_rows(monkeypatch):
    async with _isolated_database() as pool:
        await pool.execute("""
            CREATE SEQUENCE public.restore_counter CACHE 4;
            CREATE TABLE public.restore_rows(id integer PRIMARY KEY, note text NOT NULL);
            INSERT INTO public.restore_rows VALUES (1, 'from archive');
            SELECT setval('public.restore_counter', 52, true);
        """)
        archive = await bk.create_archive(pool, exclude=set())
        await pool.execute("""
            UPDATE public.restore_rows SET note='before restore';
            SELECT setval('public.restore_counter', 22, false);
        """)
        original = asyncpg.Connection.execute
        touched = asyncio.Event()

        async def stop_after_counter(conn, sql, *args, **kwargs):
            result = await original(conn, sql, *args, **kwargs)
            if "SELECT setval(" in sql and args and args[0] == 'public."restore_counter"':
                touched.set()
                await asyncio.Future()
            return result

        monkeypatch.setattr(asyncpg.Connection, "execute", stop_after_counter)
        task = asyncio.create_task(bk.restore_archive(pool, archive))
        try:
            await asyncio.wait_for(touched.wait(), 5)
        finally:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

        observer = await asyncpg.connect(DSN, database=await pool.fetchval("SELECT current_database()"))
        try:
            assert await observer.fetchval("SELECT note FROM public.restore_rows WHERE id=1") == "before restore"
            assert tuple(await observer.fetchrow(
                "SELECT last_value, is_called FROM public.restore_counter"
            )) == (22, False)
        finally:
            await observer.close()


async def test_restore_does_not_reuse_previously_cached_numbers():
    async with _isolated_database() as pool:
        await pool.execute("""
            CREATE SEQUENCE public.restore_counter CACHE 15;
            CREATE TABLE public.restore_rows(id integer PRIMARY KEY);
            INSERT INTO public.restore_rows VALUES (1);
            SELECT setval('public.restore_counter', 200, true);
        """)
        archive = await bk.create_archive(pool, exclude=set())
        peer = await asyncpg.connect(DSN, database=await pool.fetchval("SELECT current_database()"))
        try:
            await pool.execute("SELECT setval('public.restore_counter', 20, false)")
            assert await peer.fetchval("SELECT nextval('public.restore_counter')") == 20
            await bk.restore_archive(pool, archive)
            assert await peer.fetchval("SELECT nextval('public.restore_counter')") == 201
        finally:
            await peer.close()


def _archive_with_manifest(manifest, tables):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, data in {"manifest.json": json.dumps(manifest).encode(), **{
            f"data/{table}.csv": content for table, content in tables.items()
        }}.items():
            member = tarfile.TarInfo(name)
            member.size = len(data)
            tar.addfile(member, io.BytesIO(data))
    return buf.getvalue()


async def test_v1_legacy_archive_still_restores_called_default():
    async with _isolated_database() as pool:
        await pool.execute("""
            CREATE SEQUENCE public.legacy_seq CACHE 3;
            CREATE TABLE public.restore_rows(id integer PRIMARY KEY);
            INSERT INTO public.restore_rows VALUES (2);
            SELECT setval('public.legacy_seq', 7, true);
        """)
        manifest, tables = bk.parse_archive(await bk.create_archive(pool, exclude=set()))
        del manifest["sequence_is_called"]
        del manifest["tables"]  # Legacy v1 uses only row_counts to list tables.
        await pool.execute("SELECT setval('public.legacy_seq', 31, false)")
        report = await bk.restore_archive(pool, _archive_with_manifest(manifest, tables))
        assert report["restored"] == ["restore_rows"]
        assert tuple(await pool.fetchrow("SELECT last_value, is_called FROM public.legacy_seq")) == (7, True)
        assert await pool.fetchval("SELECT nextval('public.legacy_seq')") == 8


async def test_restore_role_with_setval_but_not_ownership_cannot_partially_restore():
    async with _isolated_database() as owner_pool:
        role = "bkp_restore_limited_" + uuid4().hex
        await owner_pool.execute(f"CREATE ROLE {role} NOLOGIN")
        try:
            await owner_pool.execute(f"""
                CREATE SEQUENCE public.restore_counter;
                CREATE TABLE public.restore_rows(id integer PRIMARY KEY, note text NOT NULL);
                INSERT INTO public.restore_rows VALUES (1, 'from archive');
                SELECT setval('public.restore_counter', 56, true);
                GRANT USAGE ON SCHEMA public TO {role};
                GRANT SELECT, INSERT, TRUNCATE ON public.restore_rows TO {role};
                GRANT USAGE, UPDATE ON SEQUENCE public.restore_counter TO {role};
                GRANT SET ON PARAMETER session_replication_role TO {role};
            """)
            archive = await bk.create_archive(owner_pool, exclude=set())
            await owner_pool.execute("UPDATE public.restore_rows SET note='before restore'")

            async def use_role(conn):
                await conn.execute(f"SET ROLE {role}")

            db = await owner_pool.fetchval("SELECT current_database()")
            async with asyncpg.create_pool(DSN, database=db, setup=use_role) as restricted:
                # Prove the old restore would be able to setval and COPY. The
                # only incompatible privilege is ownership for ALTER SEQUENCE.
                assert await restricted.fetchval("SELECT setval('public.restore_counter', 20, false)") == 20
                error = None
                try:
                    await bk.restore_archive(restricted, archive)
                except Exception as exc:
                    error = exc
            assert tuple(await owner_pool.fetchrow(
                "SELECT last_value, is_called FROM public.restore_counter"
            )) == (20, False)
            assert await owner_pool.fetchval("SELECT note FROM public.restore_rows WHERE id=1") == "before restore"
            assert isinstance(error, asyncpg.InsufficientPrivilegeError)
        finally:
            await owner_pool.execute(f"DROP OWNED BY {role}; DROP ROLE {role}")

async def test_overlong_manifest_name_cannot_address_truncated_sequence():
    async with _isolated_database() as pool:
        limit = await pool.fetchval("SELECT current_setting('max_identifier_length')::int")
        name = "x" * limit
        await pool.execute(f"""
            CREATE SEQUENCE public.{name} START WITH 22;
            CREATE TABLE public.restore_rows(id integer PRIMARY KEY);
            INSERT INTO public.restore_rows VALUES (1);
        """)
        manifest, tables = bk.parse_archive(await bk.create_archive(pool, exclude=set()))
        manifest["sequences"] = {name + "_other": 59}
        manifest["sequence_is_called"] = {name + "_other": True}
        error = None
        try:
            await bk.restore_archive(pool, _archive_with_manifest(manifest, tables))
        except ValueError as exc:
            error = exc
        assert tuple(await pool.fetchrow(f"SELECT last_value, is_called FROM public.{name}")) == (22, False)
        assert error is not None
