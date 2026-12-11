"""Keep startup/receipt assertions independent of CI shard ordering."""
import os
from urllib.parse import urlsplit, urlunsplit
from uuid import uuid4

import asyncpg
import pytest
import pytest_asyncio


def _loopback_uri(dsn):
    uri = urlsplit(dsn)
    host, port = uri.hostname, uri.port
    label = f"[{host}]" if host == "::1" else host
    authority = label if port is None else f"{label}:{port}"
    # asyncpg also accepts a list of hosts; validating just .hostname
    # can accidentally let a local-first list fall back outside this test.
    if (uri.scheme not in {"postgres", "postgresql"}
            or host not in {"127.0.0.1", "::1", "localhost"}
            or uri.netloc.rsplit("@", 1)[-1] != authority
            or uri.query or uri.fragment):
        raise ValueError("a single disposable loopback PostgreSQL DSN is required")
    return uri


@pytest_asyncio.fixture
async def migrated_local_dsn():
    dsn = os.getenv("INFRAGRAM_TEST_DSN")
    if not dsn:
        pytest.skip("requires a disposable PostgreSQL server")
    uri = _loopback_uri(dsn)
    name = "test_migration_" + uuid4().hex
    isolated = urlunsplit((uri.scheme, uri.netloc, "/" + name, "", ""))
    from database import db

    admin = await asyncpg.connect(dsn)
    created = False
    try:
        await admin.execute(f"CREATE DATABASE {name} TEMPLATE template0")
        created = True
        original = db.DATABASE_URL
        try:
            db.DATABASE_URL = isolated
            migrated = await db.create_pool()
        finally:
            db.DATABASE_URL = original
        try:
            if await migrated.fetchval("SELECT current_database()") != name:
                raise RuntimeError("migration pool did not open the allocated test database")
        finally:
            await migrated.close()
        yield isolated
    finally:
        try:
            if created:
                await admin.execute(f"DROP DATABASE {name}")
        finally:
            await admin.close()
