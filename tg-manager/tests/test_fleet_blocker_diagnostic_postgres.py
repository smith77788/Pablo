"""Precise fleet diagnostics distinguish a confirmed empty owner scope."""
import asyncpg
import pytest

from tests.isolated_migrated_pg import migrated_local_dsn  # noqa: F401


@pytest.mark.asyncio
async def test_empty_fleet_selection_is_observed_without_showing_foreign_ids(migrated_local_dsn):
    from services import account_clearance as clr
    from services.op_worker import _owner_factory_selection_notice

    owner, alien = 991501, 991502
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=3) as pool:
        own_id = await pool.fetchval(
            """INSERT INTO tg_accounts(owner_id,phone,is_active,session_str)
               VALUES($1,'+70000000001',false,'synthetic_disabled') RETURNING id""", owner)
        alien_id = await pool.fetchval(
            """INSERT INTO tg_accounts(owner_id,phone,is_active,session_str)
               VALUES($1,'+70000000002',true,'synthetic_inaccessible') RETURNING id""", alien)
        ids = [alien_id, alien_id + 500]
        text, observed = await _owner_factory_selection_notice(pool, owner, ids)
        assert observed is True and text == "Выбранные аккаунты не найдены в вашем флоте."
        assert (await _owner_factory_selection_notice(pool, owner, [ids[1]])) == (text, True)
        assert (await _owner_factory_selection_notice(pool, owner, [alien_id])) == (text, True)
        known, observed = await _owner_factory_selection_notice(pool, owner, [own_id, alien_id])
        assert observed is True and "1 аккаунт — аккаунт не работает" in known
        assert (await _owner_factory_selection_notice(pool, owner, [own_id])) == (known, True)
        assert (await _owner_factory_selection_notice(pool, owner, []))[0] == "Для операции не выбраны аккаунты."
        assert await clr.explain_unavailable(pool, owner + 2, clr.OP_READ, distinguish_unconfirmed=True) == (
            "В вашем флоте нет аккаунтов.")
        assert await clr.explain_unavailable(pool, owner, clr.OP_READ, ids) == ""
        assert await clr.explain_unavailable(pool, owner, clr.OP_REPORT, ids, distinguish_unconfirmed=True) == ""


@pytest.mark.asyncio
@pytest.mark.parametrize("session", ["", " \r\n\t ", "synthetic_nonblank"])
async def test_factory_session_presence_matches_local_selector(migrated_local_dsn, session):
    from services import account_clearance as clr
    from services import resource_selector
    from services.op_worker import _owner_factory_selection_notice

    owner = 991503
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=3) as pool:
        account = await pool.fetchval(
            """INSERT INTO tg_accounts(owner_id,phone,is_active,session_str)
               VALUES($1,'synthetic_factory_diagnostic',true,$2) RETURNING id""",
            owner, session)
        selected = await resource_selector.select_all_active(pool, owner, include_ids=[account])
        text, observed = await _owner_factory_selection_notice(pool, owner, [account])
        overview = await clr.explain_unavailable(pool, owner, clr.OP_CREATE, distinguish_unconfirmed=True)
        assert observed is True
        if session == "synthetic_nonblank":
            assert bool(selected)
            assert text == "Не удалось подобрать аккаунты для этого запуска. Занятость не подтверждена."
            assert overview == ""
        else:
            assert not selected
            assert "1 аккаунт — нет сохранённой сессии" in text
            assert overview == text
        assert "synthetic" not in text
