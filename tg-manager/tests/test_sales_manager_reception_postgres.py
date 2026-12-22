"""След приёма слушателя и «все аккаунты» без менеджера продаж — на живой базе.

* `audience_listener._note_state` пишет состояние в tg_accounts (schema_v502),
  а экран менеджера (`account_sales.accounts_for_owner`) его читает;
* аккаунт с активным менеджером продаж выпадает из «всех аккаунтов» мини-аппа
  (`mini_app_api.alive_accounts`): массовая операция брала его в аренду, и
  слушатель терял сессию. Явный выбор владельца — его право.
Нужен INFRAGRAM_TEST_DSN, как у остальных postgres-тестов.
"""
from __future__ import annotations

import asyncio
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")

_OWNER = 990_556_001


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


async def _clean(pool):
    for t in ("bot_sales_personas", "virtual_managers", "tg_accounts"):
        await pool.execute(f"DELETE FROM {t} WHERE owner_id = $1", _OWNER)


async def _account(pool, n):
    return int(await pool.fetchval(
        "INSERT INTO tg_accounts(owner_id, phone, session_str, is_active, username) "
        "VALUES ($1, $2, 's', TRUE, 'acc') RETURNING id", _OWNER, f"+7998000{n:04d}"))


def test_reception_state_reaches_the_manager_screen_and_sales_account_leaves_all():
    import asyncpg

    from services import account_sales as acs
    from services import audience_listener as al
    from services import bot_sales_persona as bsp
    from services.mini_app_api import alive_accounts

    async def body():
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=3)
        await _clean(pool)
        try:
            plain = await _account(pool, 1)
            sales = await _account(pool, 2)
            p = await bsp.create_persona(pool, _OWNER, "Дмитрий")
            assert await bsp.assign_to_account(pool, p["id"], _OWNER, sales)

            al._last_state.clear()
            await al._note_state(pool, sales, "waiting", "занят операцией #7")
            acs._reset_for_tests()
            rows = {r["id"]: r for r in await acs.accounts_for_owner(pool, _OWNER)}
            assert rows[sales]["reception"] == "waiting"
            assert rows[sales]["reception_reason"] == "занят операцией #7"
            assert rows[sales]["connected_at"] is None
            assert rows[plain]["reception"] is None

            await al._note_state(pool, sales, "connected")
            row = await pool.fetchrow(
                "SELECT listener_state, listener_reason, listener_connected_at "
                "FROM tg_accounts WHERE id=$1", sales)
            assert row["listener_state"] == "connected" and row["listener_reason"] is None
            assert row["listener_connected_at"] is not None
            await al._note_state(pool, sales, "")
            assert await pool.fetchval(
                "SELECT listener_state FROM tg_accounts WHERE id=$1", sales) is None

            everyone = await alive_accounts(pool, _OWNER)
            assert plain in everyone and sales not in everyone
            assert await alive_accounts(pool, _OWNER, [sales]) == [sales]
        finally:
            al._last_state.clear()
            await _clean(pool)
            await pool.close()
    _run(body())
