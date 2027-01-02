"""Запрос «свой ли аккаунт» на живой базе: номер, юзернейм, неактивные, чужие."""
from __future__ import annotations

import pytest

from tests.test_community_builder_deploy_postgres import _run, pool  # noqa: F401 — фикстуры

OWNER, OTHER = 990_011, 990_012


@pytest.fixture
def fleet(pool):  # noqa: F811
    async def _setup():
        await pool.execute("DELETE FROM tg_accounts WHERE owner_id = ANY($1::bigint[])", [OWNER, OTHER])
        rows = [(OWNER, "+70000000001", 5551, "", True),
                (OWNER, "+70000000002", None, "@Fleet_Two", True),
                (OWNER, "+70000000003", 5553, "", False),
                (OTHER, "+70000000004", 5554, "", True)]
        for o, ph, uid, un, act in rows:
            await pool.execute("INSERT INTO tg_accounts(owner_id, phone, session_str, tg_user_id, username, is_active) "
                               "VALUES($1,$2,'x',$3,$4,$5)", o, ph, uid, un, act)
    _run(_setup())
    yield pool
    _run(pool.execute("DELETE FROM tg_accounts WHERE owner_id = ANY($1::bigint[])", [OWNER, OTHER]))


def test_own_fleet_owner_on_real_db(fleet):
    from services import join_own_fleet as jof
    assert _run(jof.own_fleet_owner(fleet, [OWNER], 5551)) == OWNER
    assert _run(jof.own_fleet_owner(fleet, [OWNER], 7777, "fleet_two")) == OWNER
    assert _run(jof.own_fleet_owner(fleet, [OWNER], 5553)) is None, "выключенный аккаунт не свой"
    assert _run(jof.own_fleet_owner(fleet, [OWNER], 5554)) is None, "аккаунт чужого владельца"
    assert _run(jof.own_fleet_owner(fleet, [OWNER, OTHER], 5554)) == OTHER
    assert _run(jof.own_fleet_owner(fleet, [OWNER], 9999, "")) is None
