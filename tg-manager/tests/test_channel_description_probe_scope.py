"""Synthetic channel-scope assertions; real SQL enabled via CHANNEL_SCOPE_PG_BIN."""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest

from services.channel_description_probe_scope import resolve


def test_malformed_internal_inputs_do_not_query_db():
    async def exercise():
        pool = AsyncMock()
        plan = uuid4()
        for args in [(True, plan, 801), (0, plan, 801), (2**63, plan, 801),
                     (301, str(plan), 801), (301, plan, True), (301, plan, 2**63)]:
            assert await resolve(pool, *args) is None
        pool.fetchrow.assert_not_awaited()
    asyncio.run(exercise())


def test_credentials_are_unsealed_only_after_scoped_row(monkeypatch):
    from services.token_vault import encrypt_token

    monkeypatch.setenv("TOKEN_ENCRYPTION_KEY", "scope-test-key")
    async def exercise():
        pool = AsyncMock()
        plan = uuid4()
        first = {"channel_id": 101, "desired": "", "version": 9, "bot_id": 801,
                 "token": "801:synthetic_key"}
        pool.fetchrow.return_value = {**first, "token": encrypt_token(first["token"]), "private": 42}
        assert await resolve(pool, 301, plan, 801) == first
        pool.fetchrow.assert_awaited_once()
        assert pool.fetchrow.await_args.args[1:] == (301, plan, 801)
        for token in ("", "ENC:broken", "802:synthetic_key", "801:malformed/value"):
            pool.fetchrow.return_value = {**first, "token": token}
            assert await resolve(pool, 301, plan, 801) is None
        pool.fetchrow.return_value = first  # legacy vault plaintext
        assert await resolve(pool, 301, plan, 801) == first
    asyncio.run(exercise())


def test_probe_scope_real_postgres(monkeypatch):
    pg_bin = os.environ.get("CHANNEL_SCOPE_PG_BIN")
    if not pg_bin:
        pytest.skip("set CHANNEL_SCOPE_PG_BIN for the disposable PostgreSQL test")

    import asyncpg

    scripts = Path(__file__).resolve().parents[1] / "deploy" / "scripts"
    monkeypatch.syspath_prepend(str(scripts))
    monkeypatch.setenv("TOKEN_ENCRYPTION_KEY", "scope-test-key")
    from check_crm_read_path import ROOT, postgres
    from services.channel_description_intents import new_plan, save_stage
    from services.token_vault import encrypt_token

    async def exercise(dsn):
        async with asyncpg.create_pool(dsn) as pool:
            await pool.execute("CREATE TABLE platform_users(user_id bigint PRIMARY KEY)")
            await pool.execute("INSERT INTO platform_users VALUES (301),(302)")
            for name in ("schema.sql", "schema_v15.sql", "schema_v19.sql",
                         "schema_v48.sql", "schema_v193_channel_ownership.sql",
                         "schema_v257_entity_removal.sql", "schema_v408_channel_description_intents.sql"):
                await pool.execute((ROOT / name).read_text())
            await pool.execute("""
                ALTER TABLE managed_channels ADD COLUMN about text;
                INSERT INTO tg_accounts(id,owner_id,phone,session_str) VALUES
                  (1,301,'one','fixture'),(2,301,'two','fixture'),(3,302,'three','fixture');
                INSERT INTO managed_channels(owner_id,acc_id,channel_id,type,is_admin,is_creator,about)
                VALUES (301,1,101,'channel',true,true,'old'), (302,3,101,'channel',true,true,'foreign');
            """)
            await pool.executemany(
                "INSERT INTO managed_bots(bot_id,added_by,token) VALUES($1,$2,$3)",
                [(801,301,encrypt_token("801:synthetic_owned")), (802,302,"802:synthetic_other")],
            )
            plan = uuid4()
            assert await resolve(pool, 301, plan, 801) is None
            plan = UUID((await new_plan(pool, 301, [101], ""))["plan_id"])
            assert await resolve(pool, 301, plan, 801) is None
            await save_stage(pool, 301, plan, "canary")

            expected = {"channel_id": 101, "desired": "", "version": 1,
                        "bot_id": 801, "token": "801:synthetic_owned"}
            assert await resolve(pool, 301, plan, 801) == expected
            assert await resolve(pool, 302, plan, 802) is None
            assert await resolve(pool, 301, plan, 802) is None
            assert await resolve(pool, 301, plan, 999) is None

            async with pool.acquire() as conn:
                for sql, args in [
                    ("UPDATE channel_description_plans SET valid_until=now() WHERE id=$1", (plan,)),
                    ("UPDATE channel_description_plans SET canary_receipt='null'::jsonb WHERE id=$1", (plan,)),
                    ("UPDATE channel_description_plans SET canary_receipt='{}'::jsonb WHERE id=$1", (plan,)),
                    ("UPDATE channel_description_plans SET targets=$2::jsonb WHERE id=$1", (plan, "{}")),
                    *[("UPDATE channel_description_plans SET targets=$2::jsonb WHERE id=$1", (plan, json.dumps(value)))
                      for value in [[[101, 1, 0], [101, 2, 0]], [[101, "1", 0]], [[101, 1, -1]], [["101", 1, 0]]]],
                    ("UPDATE channel_description_intents SET version=version+1 WHERE owner_id=301", ()),
                    ("UPDATE channel_description_intents SET desired='stale' WHERE owner_id=301", ()),
                    ("UPDATE managed_channels SET acc_id=2 WHERE owner_id=301", ()),
                    ("UPDATE managed_channels SET acc_id=3 WHERE owner_id=301", ()),
                    ("UPDATE managed_channels SET is_creator=false WHERE owner_id=301", ()),
                    ("UPDATE managed_channels SET is_admin=false WHERE owner_id=301", ()),
                    ("UPDATE managed_channels SET type='group' WHERE owner_id=301", ()),
                    ("UPDATE tg_accounts SET is_active=false WHERE id=1", ()),
                    ("UPDATE managed_bots SET is_active=false WHERE bot_id=801", ()),
                    ("UPDATE managed_bots SET deleted_at=now() WHERE bot_id=801", ()),
                ]:
                    tr = conn.transaction()
                    await tr.start()
                    try:
                        await conn.execute(sql, *args)
                        assert await resolve(conn, 301, plan, 801) is None, sql
                    finally:
                        await tr.rollback()
            assert await resolve(pool, 301, plan, 801) == expected

    with postgres(Path(pg_bin)) as dsn:
        asyncio.run(exercise(dsn))
