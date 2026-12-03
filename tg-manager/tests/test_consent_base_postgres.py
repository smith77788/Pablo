"""База согласий на живой базе: импорт и сверка «бот / флот / отказ».

Заглушка пула SQL не исполняет, а сверка держится на трёх запросах к чужим
таблицам (bot_users × managed_bots, tg_accounts, contact_opt_out): опечатка в
колонке или типе видна только здесь.
"""
from __future__ import annotations

import asyncio
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
OWNER = 994051
BOT_ID = 9940510001

_LOOP: "asyncio.AbstractEventLoop | None" = None


def _run(coro):
    global _LOOP
    if _LOOP is None or _LOOP.is_closed():
        _LOOP = asyncio.new_event_loop()
        asyncio.set_event_loop(_LOOP)
    return _LOOP.run_until_complete(coro)


async def _cleanup(p):
    await p.execute("DELETE FROM consent_contacts WHERE owner_id=$1", OWNER)
    await p.execute("DELETE FROM contact_opt_out WHERE owner_id=$1", OWNER)
    await p.execute("DELETE FROM bot_users WHERE bot_id=$1", BOT_ID)
    await p.execute("DELETE FROM managed_bots WHERE bot_id=$1", BOT_ID)
    await p.execute("DELETE FROM tg_accounts WHERE owner_id=$1", OWNER)


@pytest.fixture(scope="module")
def pool():
    if not DSN:
        pytest.skip("нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")
    import asyncpg

    async def _mk():
        return await asyncpg.create_pool(DSN, min_size=1, max_size=4)

    try:
        p = _run(_mk())
    except Exception as exc:
        pytest.skip(f"Postgres по INFRAGRAM_TEST_DSN недоступен: {str(exc)[:120]}")
    _run(_cleanup(p))
    yield p
    _run(_cleanup(p))
    _run(p.close())


def test_import_and_reconcile(pool):
    from services import consent_base as cb
    from services import contact_opt_out

    async def go():
        await pool.execute(
            "INSERT INTO platform_users(user_id, username) VALUES($1,'consent_test') "
            "ON CONFLICT (user_id) DO NOTHING", OWNER)
        await pool.execute(
            "INSERT INTO managed_bots(bot_id, token, username, added_by, is_active) "
            "VALUES($1,'t','consent_test_bot',$2,TRUE)", BOT_ID, OWNER)
        await pool.execute(
            "INSERT INTO bot_users(bot_id, user_id, username) VALUES"
            "($1, 111, NULL), ($1, 222, 'Anna'), ($1, 333, NULL)", BOT_ID)
        await pool.execute(
            "INSERT INTO tg_accounts(owner_id, phone, session_str, added_at, trust_score) VALUES"
            "($1,'+70009940511','s1', now() - interval '30 days', 1.0),"
            "($1,'+70009940512','s2', now() - interval '2 hours', 1.0)", OWNER)
        await contact_opt_out.add(pool, OWNER, "333", reason="тест")

        parsed = cb.parse_rows(
            [["telegram_id", "username", "consent", "source"],
             ["111", "", "да", "бот"],
             ["", "@anna", "да", "бот"],
             ["333", "", "да", "бот"],
             ["", "@boris", "да", "форма"],
             ["", "@gleb", "нет", "форма"]], default_source=None)
        saved = await cb.import_rows(pool, OWNER, parsed["rows"])
        assert saved["saved"] == 4
        # повторный импорт не плодит дублей
        await cb.import_rows(pool, OWNER, parsed["rows"])
        rep = await cb.reconcile(pool, OWNER, "group")
        assert rep["total"] == 4
        assert rep["via_bot"] == 2          # 111 и @anna
        assert rep["opted_out"] == 1        # 333
        assert rep["via_fleet"] == 1        # @boris
        assert rep["fleet"]["accounts"] == 2
        assert rep["fleet"]["daily_capacity"] == 50 + 5
        assert rep["fleet"]["days"] == 1

    _run(go())
