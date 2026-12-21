"""Keep startup/receipt assertions independent of CI shard ordering."""
import os
from urllib.parse import SplitResult, urlsplit, urlunsplit
from uuid import uuid4

import asyncpg
import pytest
import pytest_asyncio


def _loopback_uri(dsn: str) -> SplitResult:
    uri = urlsplit(dsn)
    host, port = uri.hostname, uri.port
    label = "[::1]" if host == "::1" else host
    authority = label if port is None else f"{label}:{port}"
    # Validate the complete authority: the parser's hostname alone may
    # describe only the first member of a list of destinations.
    if (
        uri.scheme not in {"postgres", "postgresql"}
        or host not in {"127.0.0.1", "::1", "localhost"}
        or uri.netloc.rsplit("@", 1)[-1] != authority
        or uri.query
        or uri.fragment
    ):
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
