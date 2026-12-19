"""CRM list sorting reads only the current owner's deal, even with legacy rows."""

import asyncio
import os
from uuid import UUID

import pytest

from services.contacts_hub.repository import get_contacts


@pytest.mark.parametrize("foreign_contact", [None, 1, 2])
@pytest.mark.parametrize("sort_by,ordered", [
    ("reminder", [3, 2, 1, 4, 5]),
    ("touched", [2, 3, 1, 4, 5]),
    ("name", [1, 2, 3, 4, 5]),
])
def test_crm_list_sort_does_not_depend_on_foreign_deals(sort_by, ordered, foreign_contact):
    dsn = os.environ.get("INFRAGRAM_TEST_DSN")
    if not dsn:
        pytest.skip("requires disposable PostgreSQL")
    import asyncpg

    async def scenario():
        conn = await asyncpg.connect(dsn)
        try:
            # TEMP only; uniqueness and FK mirror the production schema.
            await conn.execute("""
                CREATE TEMP TABLE unified_contacts (
                    id uuid PRIMARY KEY, owner_id bigint NOT NULL,
                    first_name text, last_name text
                );
                CREATE TEMP TABLE contact_crm (
                    owner_id bigint NOT NULL, contact_id uuid NOT NULL
                        REFERENCES unified_contacts(id),
                    next_reminder_at timestamptz, last_interaction_at timestamptz,
                    UNIQUE (owner_id, contact_id)
                );
            """)
            await conn.executemany(
                "INSERT INTO unified_contacts VALUES ($1,$2,$3,NULL)",
                [(UUID(int=i), 101 if i < 6 else 202, f"Test {i}")
                 for i in range(1, 7)],
            )
            await conn.executemany(
                """INSERT INTO contact_crm VALUES (
                    $1,$2, DATE '2000-01-01'+$3::integer,
                    DATE '2000-01-01'+$4::integer)""",
                [(101, UUID(int=2), 20, 20),
                 (101, UUID(int=3), 10, 10),
                 (101, UUID(int=5), None, None),
                 (202, UUID(int=6), 1, 40)],
            )
            # Check that a lone mismatched deal cannot move a contact out
            # of the unknown-date group, and that a dirty duplicate can't
            # crash either page. Both rows are allowed by the old schema.
            if foreign_contact is not None:
                await conn.execute(
                    """INSERT INTO contact_crm VALUES
                    (202,$1,DATE '2000-01-01',DATE '2001-01-01')""",
                    UUID(int=foreign_contact),
                )
            seen = []
            for offset in (0, 2, 4):
                page = await get_contacts(
                    conn, 101, sort_by=sort_by, limit=2, offset=offset,
                )
                assert page["total"] == 5
                seen.extend(c["id"].int for c in page["contacts"])
            assert seen == ordered
        finally:
            await conn.close()

    asyncio.run(scenario())
