"""Keep startup/receipt assertions independent of CI shard ordering."""
import os
from urllib.parse import urlsplit, urlunsplit
from uuid import uuid4

import asyncpg
import pytest
import pytest_asyncio


@pytest_asyncio.fixture
async def migrated_local_dsn():
    dsn = os.getenv("INFRAGRAM_TEST_DSN")
    if not dsn:
        pytest.skip("requires a disposable PostgreSQL server")
    uri = urlsplit(dsn)
    assert uri.scheme in {"postgres", "postgresql"}
    assert uri.hostname in {"127.0.0.1", "::1", "localhost"} and not uri.query and not uri.fragment
    name = "test_migration_" + uuid4().hex
    isolated = urlunsplit((uri.scheme, uri.netloc, "/" + name, "", ""))
    from database import db

    admin = await asyncpg.connect(dsn)
    created = False
    try:
        await admin.execute(f"CREATE DATABASE {name}")
        created = True
        original = db.DATABASE_URL
        try:
            db.DATABASE_URL = isolated
            migrated = await db.create_pool()
        finally:
            db.DATABASE_URL = original
        await migrated.close()
        yield isolated
    finally:
        try:
            if created:
                await admin.execute(f"DROP DATABASE {name} WITH (FORCE)")
        finally:
            await admin.close()
