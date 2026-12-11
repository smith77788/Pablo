"""Worker-first startup must load routing from the core schema, without HTTP bootstrap."""
from pathlib import Path

import asyncpg
import pytest

from services.health_transport_settings import InvalidHealthTransportSettings, load
from services.proxy_policy import DEFAULT_POLICY
from tests.isolated_migrated_pg import migrated_local_dsn  # noqa: F401 (pytest fixture)


@pytest.mark.asyncio
async def test_core_migrations_supply_health_transport_without_mini_app(migrated_local_dsn):
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=2) as pool:
        owner = 91823102
        missing = await load(pool, owner)
        assert (missing.proxy_policy, missing.ipv6_subnet) == (DEFAULT_POLICY, "")
        await pool.execute("INSERT INTO platform_users(user_id) VALUES($1)", owner)
        assert await load(pool, owner) == missing
        raw = '{"proxy_policy":"strict","ipv6_subnet":"2001:db8:abcd::12/64"}'
        await pool.execute("UPDATE platform_users SET settings_json=$2 WHERE user_id=$1", owner, raw)
        # The prospective migration and old HTTP bootstrap can run in either
        # order; neither may replace the type, owner data, or routing policy.
        migration = Path(__file__).resolve().parents[1] / "schema_v433_health_transport_settings.sql"
        await pool.execute("ALTER TABLE platform_users ADD COLUMN IF NOT EXISTS settings_json TEXT")
        await pool.execute(migration.read_text(encoding="utf-8"))
        assert await pool.fetchval("SELECT settings_json FROM platform_users WHERE user_id=$1", owner) == raw
        saved = await load(pool, owner)
        assert (saved.proxy_policy, saved.ipv6_subnet) == ("strict", "2001:db8:abcd::/64")
        await pool.execute("UPDATE platform_users SET settings_json='[]' WHERE user_id=$1", owner)
        with pytest.raises(InvalidHealthTransportSettings):
            await load(pool, owner)
