"""«Что дальше» на настоящей базе: запросы фактов и граница владельца."""
import asyncpg
import pytest

from services import object_next as on
from tests.isolated_migrated_pg import migrated_local_dsn  # noqa: F401

OWNER, OTHER = 993601, 993602


async def _account(pool, owner, phone, proxy_id=None):
    return await pool.fetchval(
        "INSERT INTO tg_accounts(owner_id, phone, session_str, is_active, proxy_id) VALUES($1,$2,'',true,$3) RETURNING id",
        owner, phone, proxy_id)


async def _channel(pool, owner, acc, ch_id, kind="channel", members=10):
    await pool.execute(
        "INSERT INTO managed_channels(owner_id, acc_id, channel_id, title, type, members_count, is_admin, is_creator) "
        "VALUES($1,$2,$3,'Тест',$4,$5,true,true)", owner, acc, ch_id, kind, members)


@pytest.mark.asyncio
async def test_facts_are_read_from_the_owners_rows_only(migrated_local_dsn):
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=3) as pool:
        acc = await _account(pool, OWNER, "+70000000601")
        await _channel(pool, OWNER, acc, -100993601, members=12)

        steps = await on.steps_for(pool, OWNER, "channel", -100993601)
        assert [s["id"] for s in steps] == ["ch_first_post", "ch_invite", "ch_autopost"]

        acc_steps = await on.steps_for(pool, OWNER, "account", acc)
        assert [s["id"] for s in acc_steps] == ["acc_proxy", "acc_autopost"]
        assert acc_steps[1]["args"] == [[-100993601]]

        # Чужой владелец не видит ни аккаунта, ни канала.
        assert await on.steps_for(pool, OTHER, "channel", -100993601) is None
        assert await on.steps_for(pool, OTHER, "account", acc) is None


@pytest.mark.asyncio
async def test_autopost_and_admin_remove_their_steps(migrated_local_dsn):
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=3) as pool:
        acc = await _account(pool, OWNER, "+70000000602")
        ch = -100993602
        await _channel(pool, OWNER, acc, ch, members=5000)
        await pool.execute(
            "INSERT INTO operation_queue(owner_id, op_type, status, params) "
            "VALUES($1,'mass_publish','scheduled',$2::jsonb)",
            OWNER, '{"channel_ids": [%d], "repeat_interval_min": 60}' % ch)
        steps = await on.steps_for(pool, OWNER, "channel", ch)
        assert "ch_autopost" not in [s["id"] for s in steps]
        assert "ch_va" in [s["id"] for s in steps]
        # Автопостинг по каналу аккаунта виден и на карточке аккаунта.
        assert "acc_autopost" not in [s["id"] for s in await on.steps_for(pool, OWNER, "account", acc)]

        await pool.execute(
            "INSERT INTO va_channel_admin(owner_id, channel_id, enabled) VALUES($1,$2,true)", OWNER, ch)
        steps = await on.steps_for(pool, OWNER, "channel", ch)
        assert "ch_va" not in [s["id"] for s in steps]


@pytest.mark.asyncio
async def test_dead_proxy_is_seen(migrated_local_dsn):
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=3) as pool:
        pid = await pool.fetchval(
            "INSERT INTO user_proxies(owner_id, proxy_url, is_alive, last_check) "
            "VALUES($1,'x',false,NOW()) RETURNING id", OWNER)
        acc = await _account(pool, OWNER, "+70000000603", proxy_id=pid)
        steps = await on.steps_for(pool, OWNER, "account", acc)
        assert steps[0]["label"] == "🌐 Сменить прокси" and steps[0]["args"] == [acc, pid]


@pytest.mark.asyncio
async def test_bot_facts_and_owner_boundary(migrated_local_dsn):
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=3) as pool:
        bot = 993600111
        await pool.execute(
            "INSERT INTO managed_bots(token, bot_id, username, is_active, added_by) "
            "VALUES('t-993600111', $1, 'shop_bot', true, $2)", bot, OWNER)
        steps = await on.steps_for(pool, OWNER, "bot", bot)
        assert [s["id"] for s in steps] == ["bot_links", "bot_funnel", "bot_manager"]
        assert await on.steps_for(pool, OTHER, "bot", bot) is None

        await pool.execute(
            "INSERT INTO bot_users(bot_id, user_id, is_active) VALUES($1, 1, true), ($1, 2, true)", bot)
        await pool.execute(
            "INSERT INTO funnels(bot_id, name, trigger_type) VALUES($1, 'Старт', 'start')", bot)
        await pool.execute(
            "INSERT INTO bot_sales_personas(owner_id, bot_id, name) VALUES($1, $2, 'Аня')", OWNER, bot)
        steps = await on.steps_for(pool, OWNER, "bot", bot)
        assert [s["id"] for s in steps] == ["bot_broadcast"]
        assert steps[0]["args"] == [bot, "@shop_bot", 2]
