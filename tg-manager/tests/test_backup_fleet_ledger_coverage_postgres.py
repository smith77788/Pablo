"""Disaster-recovery drills must not mark an uncovered fleet snapshot safe."""
import os
from urllib.parse import urlsplit
from uuid import uuid4

import asyncpg
import pytest

from services import account_budget, db_backup


@pytest.mark.asyncio
# Бэкап по умолчанию (с 22.12 журналы лимитов в нём есть) и бэкап, из
# которого их исключили явно (DB_BACKUP_EXCLUDE): второй учение не пропускает.
@pytest.mark.parametrize("ledgers_excluded", [False, True])
async def test_fleet_daily_budget_coverage_is_reported(ledgers_excluded):
    dsn = os.getenv("INFRAGRAM_TEST_DSN", "")
    source = urlsplit(dsn)
    if source.hostname != "127.0.0.1":
        pytest.skip("requires disposable loopback PostgreSQL")
    db_name = "fixture_fleet_backup_" + uuid4().hex
    control = await asyncpg.connect(dsn)
    try:
        await control.execute(f'CREATE DATABASE "{db_name}"')
        fixture_dsn = source._replace(path="/" + db_name).geturl()
        try:
            async with asyncpg.create_pool(fixture_dsn, min_size=1, max_size=2) as pool:
                await pool.execute("""
                    CREATE TABLE tg_accounts (id bigint PRIMARY KEY);
                    CREATE TABLE operation_audit (
                        owner_id bigint,
                        operation_id bigint,
                        account_id bigint REFERENCES tg_accounts(id),
                        action text,
                        result text,
                        occurred_at timestamptz DEFAULT NOW()
                    );
                    CREATE TABLE dm_campaign_log (fixture bigint);
                    INSERT INTO tg_accounts VALUES (10), (20);
                    INSERT INTO operation_audit (owner_id, account_id, action, result)
                        VALUES (1, 10, 'post', 'ok'), (1, 10, 'post', 'ok'), (2, 20, 'post', 'ok');
                """)
                before = await account_budget.filter_within_budget(pool, [10, 20], limit=2)
                assert before == ([20], [10])
                archive = await db_backup.create_archive(
                    pool, exclude={"operation_audit", "dm_campaign_log"} if ledgers_excluded else None)
                drill = await db_backup.restore_drill(pool, archive)
                assert drill["ok"] is (not ledgers_excluded)
                absent = ["dm_campaign_log", "operation_audit"] if ledgers_excluded else []
                assert drill["missing_fleet_budget_ledgers"] == absent
                assert await account_budget.filter_within_budget(pool, [10, 20], limit=2) == before
        finally:
            await control.execute(f'DROP DATABASE "{db_name}"')
    finally:
        await control.close()
