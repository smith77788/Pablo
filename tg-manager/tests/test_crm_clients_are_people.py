"""«Клиенты» CRM — люди, пришедшие к бизнесу, а не весь справочник.

Жалоба владельца 25.12.2026 (снимок экрана): в «Клиентах» стояли боты
(@binodex_bot, @TotalBeastBot…) и чаты — всё, что попало в справочник из
адресной книги аккаунта. Клиент CRM теперь — тот, кто в воронке, заведён во
вкладке «Клиенты» или сам писал бизнесу (бизнес-чат, бот-продавец,
ретранслятор); бот (ник на «bot») и чат (отрицательный id) — никогда.
"""
from __future__ import annotations

import asyncio
import os
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
DSN = os.getenv("INFRAGRAM_TEST_DSN", "")


def test_the_crm_list_asks_for_people_only():
    src = (ROOT / "services/mini_app_broadcast.py").read_text(encoding="utf-8")
    fn = src[src.index("async def crm_contacts"):src.index("rows = []", src.index("async def crm_contacts"))]
    assert "crm_people=True" in fn, "список «Клиенты» снова показывает весь справочник"


def test_people_rule_is_in_the_shared_where():
    from services.contacts_hub import repository as repo
    where, params, _ = repo._segment_where(7, {"crm_people": True, "include_excluded": True,
                                               "include_inactive": True})
    assert repo.CRM_PEOPLE_SQL in where and params == [7]
    sql = repo.CRM_PEOPLE_SQL
    assert "NOT ILIKE '%bot'" in sql and "telegram_user_id > 0" in sql
    for src in ("contact_crm", "vault_messages", "bot_sales_dialogs", "relay_sessions", "crm_client"):
        assert src in sql, src
    plain, _, _ = repo._segment_where(7, {"include_excluded": True, "include_inactive": True})
    assert "vault_messages" not in plain, "справочник «Контакты» тоже стал фильтроваться"


_SETUP = """
CREATE TEMP TABLE unified_contacts(id uuid primary key, owner_id bigint, telegram_user_id bigint,
  username text, custom_fields jsonb default '{}', excluded bool default false);
CREATE TEMP TABLE contact_crm(contact_id uuid, owner_id bigint);
CREATE TEMP TABLE vault_messages(owner_id bigint, chat_id bigint, direction text);
CREATE TEMP TABLE bot_sales_dialogs(owner_id bigint, customer_chat_id bigint);
CREATE TEMP TABLE relay_sessions(bot_id bigint, user_id bigint);
CREATE TEMP TABLE managed_bots(bot_id bigint, added_by bigint);
INSERT INTO unified_contacts VALUES
 ('00000000-0000-0000-0000-000000000001',7,101,'anna','{}'),
 ('00000000-0000-0000-0000-000000000002',7,102,'binodex_bot','{}'),
 ('00000000-0000-0000-0000-000000000003',7,103,'oleg','{}'),
 ('00000000-0000-0000-0000-000000000004',7,-100500,'chan','{}'),
 ('00000000-0000-0000-0000-000000000005',7,105,'ira','{}'),
 ('00000000-0000-0000-0000-000000000006',7,NULL,NULL,'{"crm_client":true}'),
 ('00000000-0000-0000-0000-000000000007',7,107,'petr','{}'),
 ('00000000-0000-0000-0000-000000000008',7,108,'stranger','{}');
INSERT INTO vault_messages VALUES (7,101,'in'),(7,102,'in'),(7,108,'out'),(7,-100500,'in');
INSERT INTO bot_sales_dialogs VALUES (7,103),(8,108);
INSERT INTO managed_bots VALUES (1,7);
INSERT INTO relay_sessions VALUES (1,105);
INSERT INTO contact_crm VALUES ('00000000-0000-0000-0000-000000000007',7),
                               ('00000000-0000-0000-0000-000000000002',7);
"""


@pytest.mark.skipif(not DSN, reason="нужен живой Postgres: INFRAGRAM_TEST_DSN")
def test_bots_chats_and_strangers_are_not_clients_postgres():
    import asyncpg
    from services.contacts_hub import repository as repo
    where, params, _ = repo._segment_where(7, {"crm_people": True, "include_excluded": True,
                                               "include_inactive": True})

    async def go():
        con = await asyncpg.connect(DSN)
        try:
            async with con.transaction():
                await con.execute(_SETUP)
                rows = await con.fetch(
                    f"SELECT COALESCE(username, '(в Клиентах)') AS u FROM unified_contacts "
                    f"WHERE {where} ORDER BY id", *params)
                return [r["u"] for r in rows]
        finally:
            await con.close()

    got = asyncio.run(go())
    # Бот в воронке и в бизнес-чате — всё равно не клиент; чат — тоже; человек,
    # которому только писали мы или который писал другому владельцу, — нет.
    assert got == ["anna", "oleg", "ira", "(в Клиентах)", "petr"]
