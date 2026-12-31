"""Owner-scoped Compose existence on isolated PostgreSQL, never Telegram."""
from __future__ import annotations

import asyncio
import os

import asyncpg
import pytest

from services import telegram_ai_compose as ai


DSN = os.environ.get("INFRAGRAM_TEST_DSN")
pytestmark = pytest.mark.skipif(not DSN, reason="isolated INFRAGRAM_TEST_DSN required")


def test_compose_scope_matches_the_four_owned_message_sources():
    async def work():
        conn = await asyncpg.connect(DSN)
        try:
            # Shadow every production relation with a temporary one, then
            # restrict resolution to pg_temp: no production table fallback.
            await conn.execute("""
                CREATE TEMP TABLE inbox_messages
                    (owner_id bigint, peer_user_id bigint);
                CREATE TEMP TABLE vault_messages
                    (owner_id bigint, chat_id bigint, is_deleted boolean);
                CREATE TEMP TABLE bot_sales_dialogs
                    (owner_id bigint, customer_chat_id bigint, history jsonb);
                CREATE TEMP TABLE relay_messages (session_id bigint);
                CREATE TEMP TABLE relay_sessions (id bigint, bot_id bigint, user_id bigint);
                CREATE TEMP TABLE managed_bots (bot_id bigint, added_by bigint);
                SET search_path TO pg_temp;
                INSERT INTO inbox_messages VALUES (41,11), (42,21);
                INSERT INTO vault_messages VALUES
                    (41,12,false), (41,15,true), (42,22,false);
                INSERT INTO bot_sales_dialogs VALUES
                    (41,13,'[{"role":"user"}]'),
                    (41,17,'[{"role":"assistant"}]'),
                    (41,18,'[]'),
                    (41,19,'[{"role":"system"}]'),
                    (41,20,'{"role":"user"}'),
                    (42,23,'[{"role":"user"}]');
                INSERT INTO managed_bots VALUES (1,41), (2,42);
                INSERT INTO relay_sessions VALUES (1,1,14), (2,2,24), (3,1,25);
                INSERT INTO relay_messages VALUES (1), (2);
            """)
            for peer in (11, 12, 13, 14, 17):
                assert await ai._known_peer(conn, 41, peer, vault=False), peer
            for peer in (15, 18, 19, 20, 21, 22, 23, 24, 25, 99):
                assert not await ai._known_peer(conn, 41, peer, vault=False), peer
            assert await ai._known_peer(conn, 41, 12, vault=True)
            assert await ai._known_peer(conn, 41, 15, vault=True)
            assert not await ai._known_peer(conn, 41, 22, vault=True)

            # The first source may be unavailable, but a later positive owner
            # proof is still decisive. Absence cannot be certified in that case.
            await conn.execute("DROP TABLE pg_temp.inbox_messages")
            assert await ai._known_peer(conn, 41, 12, vault=False)
            with pytest.raises(ai.ComposeError) as error:
                await ai._known_peer(conn, 41, 99, vault=False)
            assert error.value.status == 503
        finally:
            await conn.close()

    asyncio.run(work())
