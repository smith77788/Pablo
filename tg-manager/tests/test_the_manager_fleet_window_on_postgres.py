"""Окно и поиск аккаунтов для менеджера — на живом Postgres.

ДАННЫЕ СИНТЕТИЧЕСКИЕ: сессии выдуманы, это не настоящие аккаунты. Замыслы 1, 8, 12.
"""
from __future__ import annotations

import asyncio
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(not DSN, reason="нужен живой Postgres")

_OWNER = 990_998_911
_ALIEN = 990_998_912


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def test_okno_poisk_i_privyazannye():
    import asyncpg

    from services import account_sales as acs

    async def go():
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        try:
            await pool.execute("DELETE FROM tg_accounts WHERE owner_id = ANY($1::bigint[])",
                               [_OWNER, _ALIEN])
            ids = []
            for n in range(7):
                ids.append(await pool.fetchval(
                    "INSERT INTO tg_accounts(owner_id, phone, username, first_name, "
                    "session_str, is_active) VALUES($1,$2,$3,$4,'synthetic-not-a-session',TRUE) "
                    "RETURNING id", _OWNER, f"+38000{n:05d}", f"nick{n}", f"Имя {n}"))
            await pool.execute(
                "INSERT INTO tg_accounts(owner_id, phone, username, first_name, session_str, "
                "is_active) VALUES($1,'+380999','alien','Чужой','synthetic-not-a-session',TRUE)",
                _ALIEN)
            first = await acs.accounts_page(pool, _OWNER, limit=3)
            last = ids[-1]
            # Привязанный за краем окна обязан приехать вместе с окном.
            with_bound = await acs.accounts_page(pool, _OWNER, limit=3, include_ids=[last])
            found = await acs.accounts_page(pool, _OWNER, search="nick5")
            alien_search = await acs.accounts_page(pool, _OWNER, search="alien")
            await pool.execute("DELETE FROM tg_accounts WHERE owner_id = ANY($1::bigint[])",
                               [_OWNER, _ALIEN])
            return first, with_bound, found, alien_search, ids
        finally:
            await pool.close()

    first, with_bound, found, alien_search, ids = _run(go())
    # Окно меньше парка — и это сказано числом, а не умолчанием.
    assert len(first["items"]) == 3 and first["total"] == 7 and first["has_more"] is True
    assert [a["id"] for a in first["items"]] == ids[:3]
    # Привязанный аккаунт №7 в окне из трёх — иначе форма сняла бы привязку.
    assert ids[-1] in [a["id"] for a in with_bound["items"]]
    assert len(with_bound["items"]) == 4
    # Поиск достаёт тех, до кого окно не дошло.
    assert [a["id"] for a in found["items"]] == [ids[5]] and found["total"] == 1
    # Чужой аккаунт не находится ни по какому запросу.
    assert alien_search["items"] == [] and alien_search["total"] == 0
