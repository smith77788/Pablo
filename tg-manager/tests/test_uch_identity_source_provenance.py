"""Exercise identity's actual SELECTs against disposable synthetic SQL rows."""
import sqlite3
import unittest
from unittest.mock import AsyncMock

from services.contacts_hub.identity_engine import build_identity_graph


class _FixturePool:
    def __init__(self):
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            CREATE TABLE unified_contacts (id TEXT PRIMARY KEY, owner_id BIGINT);
            CREATE TABLE tg_accounts (
                id BIGINT PRIMARY KEY, owner_id BIGINT, first_name TEXT, phone TEXT
            );
            CREATE TABLE contact_sources (contact_id TEXT, account_id BIGINT, local_name TEXT);
            INSERT INTO unified_contacts VALUES ('contact-fixture', 44);
            INSERT INTO tg_accounts VALUES (7,44,'fixture','fixture'), (8,45,'fixture','fixture');
            INSERT INTO contact_sources VALUES ('contact-fixture',7,'safe'),
                ('contact-fixture',8,'misattributed'), ('contact-fixture',9,'orphan');
        """)
        self.execute = AsyncMock()  # Existing cache writes are simulated; never run.

    def _query(self, sql, *args):
        return self.db.execute(sql, {str(i): v for i, v in enumerate(args, 1)})

    async def fetchrow(self, sql, *args):
        return self._query(sql, *args).fetchone()

    async def fetch(self, sql, *args):
        return [dict(row) for row in self._query(sql, *args).fetchall()]


class IdentitySourceProvenanceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.pool = _FixturePool()
        self.addCleanup(self.pool.db.close)

    async def test_only_current_same_owner_account_is_an_identity_source(self):
        result = await build_identity_graph(self.pool, 44, "contact-fixture")
        self.assertEqual(result["identities"], [{
            "type": "tg_account", "value": "Account #7", "is_primary": False,
            "confidence": 1.0, "source": "sync",
        }])
        self.assertEqual(result["total_count"], 1)

    async def test_same_id_does_not_expose_sources_to_another_workspace(self):
        self.assertEqual(await build_identity_graph(self.pool, 45, "contact-fixture"), {})
        self.pool.execute.assert_not_awaited()
