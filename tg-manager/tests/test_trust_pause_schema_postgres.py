"""Fleet workers must not start on a recorded but incomplete v433 schema."""
import asyncpg
import pytest
from tests.test_trust_snapshot_consistency_postgres import local_test_dsn  # noqa: F401


@pytest.mark.asyncio
@pytest.mark.parametrize("drift", ["disabled", "wrong_update_column", "missing_column"])
async def test_pool_rejects_incomplete_trust_pause_schema(local_test_dsn, monkeypatch, drift):
    from database import db

    monkeypatch.delenv("SCHEMA_STRICT", raising=False)
    monkeypatch.setattr(db, "DATABASE_URL", local_test_dsn)
    baseline = await db.create_pool()
    await baseline.close()
    pools = []
    connect_pool = asyncpg.create_pool

    async def track_pool(*a, **kw):
        pool = await connect_pool(*a, **kw)
        pools.append(pool)
        return pool

    monkeypatch.setattr(asyncpg, "create_pool", track_pool)
    conn = await asyncpg.connect(local_test_dsn)
    trigger = "tg_accounts_clear_trust_neutral_pause"
    changed = False
    try:
        assert await conn.fetchval(
            "SELECT status='ok' FROM schema_migrations WHERE filename='schema_v433_trust_neutral_pause.sql'",
        )
        if drift == "disabled":
            await conn.execute(f"ALTER TABLE tg_accounts DISABLE TRIGGER {trigger}")
        elif drift == "wrong_update_column":
            await conn.execute(f"DROP TRIGGER {trigger} ON tg_accounts")
            await conn.execute(
                f"CREATE TRIGGER {trigger} BEFORE UPDATE OF status_reason ON tg_accounts "
                "FOR EACH ROW EXECUTE FUNCTION tg_accounts_fence_trust_neutral_pause()",
            )
        else:
            await conn.execute("ALTER TABLE tg_accounts RENAME COLUMN trust_neutral_pause_at TO fixture_pause_renamed")
        changed = True
        with pytest.raises(db.SchemaMigrationError, match="schema_v433"):
            await db.create_pool()
        assert len(pools) == 1 and pools[0].is_closing()
    finally:
        for pool in pools:
            if not pool.is_closing():
                pool.terminate()
        if changed and drift == "disabled":
            await conn.execute(f"ALTER TABLE tg_accounts ENABLE TRIGGER {trigger}")
        elif changed and drift == "wrong_update_column":
            await conn.execute(f"DROP TRIGGER {trigger} ON tg_accounts")
            await conn.execute(
                f"CREATE TRIGGER {trigger} BEFORE UPDATE OF cooldown_until ON tg_accounts "
                "FOR EACH ROW EXECUTE FUNCTION tg_accounts_fence_trust_neutral_pause()",
            )
        elif changed:
            await conn.execute("ALTER TABLE tg_accounts RENAME COLUMN fixture_pause_renamed TO trust_neutral_pause_at")
        await conn.close()
