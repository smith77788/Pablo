"""Exercise Farm digest evidence categories on PostgreSQL, without sending a notification."""
import asyncpg
import pytest

from tests.isolated_migrated_pg import migrated_local_dsn  # noqa: F401


@pytest.mark.asyncio
@pytest.mark.parametrize("mixed", [True, False])
async def test_farm_digest_separates_publications_and_bot_checks(migrated_local_dsn, mixed):
    from services.resource_farm_runner import digest_text

    owner = 982431
    conn = await asyncpg.connect(migrated_local_dsn)
    try:
        if mixed:
            channel = await conn.fetchval(
                """INSERT INTO farm_resources(owner_id,kind,title)
                   VALUES($1,'channel','fixture-channel') RETURNING id""", owner)
            bot = await conn.fetchval(
                """INSERT INTO farm_resources(owner_id,kind,title)
                   VALUES($1,'bot','fixture-bot') RETURNING id""", owner)
            foreign = await conn.fetchval(
                """INSERT INTO farm_resources(owner_id,kind,title)
                   VALUES($1,'bot','foreign-fixture') RETURNING id""", owner + 1)
            await conn.executemany(
                """INSERT INTO farm_post_log(resource_id,owner_id,slot_at,posted_at,source,ok,scheduled)
                   VALUES($1,$2,now()+make_interval(hours=>$3),now()+make_interval(hours=>$3),$4,$5,$6)""",
                [(channel, owner, -1, "ai", True, False),
                 (channel, owner, -2, "", True, False),  # legacy source without metadata
                 (channel, owner, -3, "template", True, True),  # scheduled historical receipt
                 (channel, owner, 2, "template", True, True),
                 (channel, owner, -7, "template", False, True),  # deleted/failed placement
                 (channel, owner, -8, "template", None, True),  # unknown placement  # confirmed, scheduled for later
                 (channel, owner, 3, "", True, False),  # impossible future immediate entry, not evidence
                 (channel, owner, -25, "", True, False),
                 (bot, owner, -4, "heartbeat", True, False),
                 (bot, owner, -5, "heartbeat", False, False),
                 (bot, owner, -6, "heartbeat", None, False),
                 (bot, owner, -26, "heartbeat", True, False),
                 (foreign, owner + 1, -4, "heartbeat", True, False)],
            )
        # The report must work in a read-only transaction. No real calls or
        # notification claims are needed to verify the exact delivered text.
        async with conn.transaction(readonly=True):
            lines = (await digest_text(conn, owner)).splitlines()
        assert f"Публикаций за сутки (по журналу): {2 if mixed else 0}" in lines
        assert ("Срок по расписанию наступил за сутки (публикация не проверена): 1" in lines) is mixed
        assert f"Успешных проверок ботов за сутки: {1 if mixed else 0}" in lines
        assert ("Подтверждённых записей в будущем расписании: 1" in lines) is mixed
        assert not await conn.fetchval("SELECT EXISTS (SELECT FROM farm_digest_log WHERE owner_id=$1)", owner)
    finally:
        await conn.close()


@pytest.mark.asyncio
async def test_farm_digest_uses_half_open_24h_window_for_elapsed_records(migrated_local_dsn):
    from services.resource_farm_runner import digest_text

    owner = 982432
    conn = await asyncpg.connect(migrated_local_dsn)
    try:
        # PostgreSQL now() remains fixed for fixture creation and report.
        async with conn.transaction():
            await conn.execute("SET LOCAL TIME ZONE 'Pacific/Kiritimati'")
            resource = await conn.fetchval(
                """INSERT INTO farm_resources(owner_id,kind,title)
                   VALUES($1,'channel','fixture') RETURNING id""", owner)
            await conn.execute(
                """INSERT INTO farm_post_log(resource_id,owner_id,slot_at,posted_at,source,ok,scheduled)
                   VALUES ($1,$2,now()-interval '24 hours',now()-interval '24 hours','ai',TRUE,FALSE),
                          ($1,$2,now(),now(),'template',TRUE,TRUE),
                          ($1,$2,now()+interval '1 microsecond',now()+interval '1 microsecond','template',TRUE,TRUE)""",
                resource, owner,
            )
            lines = (await digest_text(conn, owner)).splitlines()
            assert "Публикаций за сутки (по журналу): 0" in lines
            assert "Срок по расписанию наступил за сутки (публикация не проверена): 1" in lines
            assert "Подтверждённых записей в будущем расписании: 1" in lines
    finally:
        await conn.close()
