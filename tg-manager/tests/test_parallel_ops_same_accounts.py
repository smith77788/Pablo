"""Несколько операций на одних аккаунтах идут одновременно.

Владелец 28.12.2026: «Убедись, что теперь я могу запустить несколько операций
с тех же аккаунтов и они будут исполняться параллельно». Две дыры оставались
после того, как слушатель входящих стал совладельцем аккаунта:

  * слушатель занимал одно из OP_ACCOUNT_MAX_SHARED_OPS мест, поэтому на
    слушающем аккаунте одновременно шли только две операции, а не три;
  * проверка аккаунтов открывала СВОЁ подключение и на аккаунте, где уже
    работала другая операция, получала «сессия используется — проверка
    отложена». Теперь она идёт через то же общее подключение.
"""
from __future__ import annotations

import asyncio

import pytest

from services import account_manager as am
from services import op_worker as ow
from services import shared_sessions as ss


@pytest.fixture(autouse=True)
def _flag_and_cleanup(monkeypatch):
    ss.force(True)
    ow._accounts_in_use.clear()
    ow._operation_account_locks.clear()
    ow._op_shares.clear()
    ow._listener_shares.clear()
    monkeypatch.setattr(ow, "_db_pool", None)
    yield
    ss.force(None)
    ss.set_mode(None)
    ss._entries.clear()
    ow._accounts_in_use.clear()
    ow._operation_account_locks.clear()
    ow._op_shares.clear()
    ow._listener_shares.clear()


def _accs(*ids):
    return [{"id": i} for i in ids]


@pytest.mark.asyncio
async def test_listener_does_not_take_an_operation_slot(monkeypatch):
    monkeypatch.setattr(ow, "_MAX_SHARED_OPS", 2)
    assert await ow.claim_listener_share(7)
    a = await ow._claim_available_accounts(1, _accs(7), owner_id=5)
    b = await ow._claim_available_accounts(2, _accs(7), owner_id=5)
    c = await ow._claim_available_accounts(3, _accs(7), owner_id=5)
    assert [x["id"] for x in a] == [7] and [x["id"] for x in b] == [7], (
        "две операции идут на слушающем аккаунте при потолке в две")
    assert c == [], "потолок операций на аккаунт по-прежнему действует"


class _Conn:
    def __init__(self):
        self.connected = True
        self.me_calls = 0

    def is_connected(self):
        return self.connected

    async def disconnect(self):
        self.connected = False

    async def get_me(self):
        self.me_calls += 1

        class _Me:
            id, username, first_name, last_name = 1, "u", "Аня", ""
            phone, premium, photo = "1", False, None
        return _Me()


def test_health_probe_joins_the_shared_connection_of_a_running_operation(monkeypatch):
    async def scenario():
        conn = _Conn()

        async def _connect():
            return conn

        # Другая операция держит общее подключение аккаунта.
        op_handle = ss.SharedClient("key-7", 7, _connect, _Conn)
        await op_handle.connect()
        noted = []
        monkeypatch.setattr(am, "_session_key", lambda s, d: "key-7")
        monkeypatch.setattr(am, "_try_acquire_session", lambda k, h=None: False)

        async def _no_yield(k):
            return False

        monkeypatch.setattr(am, "_yield_soft_hold", _no_yield)
        monkeypatch.setattr(am, "_retry_health_transport_close", lambda k: False)
        monkeypatch.setattr(am, "_note_session_holder", lambda k, c: noted.append(k))
        monkeypatch.setattr(am, "_make_client", lambda *a, **k: (
            pytest.fail("проверка не открывает своё подключение") if k.get("_mutex_managed")
            else ss.SharedClient("key-7", 7, _connect, _Conn)))

        res = await am.check_account_status_full(
            "session-string-xyz", _acc={"id": 7, "owner_id": 5}, check_spambot=False)
        holders_after = ss.holders("key-7")
        await op_handle.disconnect()
        return res, conn, noted, holders_after

    res, conn, noted, holders_after = asyncio.run(scenario())
    assert not res.get("session_busy"), res
    assert res["status"] == "active" and conn.me_calls == 1
    assert noted == [], "запись мьютекса принадлежит общему подключению"
    assert holders_after == 1, "проверка отпустила своё участие, операция осталась"


def test_health_probe_stays_busy_without_a_shared_connection(monkeypatch):
    monkeypatch.setattr(am, "_session_key", lambda s, d: "key-8")
    monkeypatch.setattr(am, "_try_acquire_session", lambda k, h=None: False)

    async def _no_yield(k):
        return False

    monkeypatch.setattr(am, "_yield_soft_hold", _no_yield)
    monkeypatch.setattr(am, "_retry_health_transport_close", lambda k: False)
    monkeypatch.setattr(am, "_make_client", lambda *a, **k: pytest.fail("подключаться нельзя"))
    res = asyncio.run(am.check_account_status_full(
        "session-string-xyz", _acc={"id": 8, "owner_id": 5}, check_spambot=False))
    assert res["session_busy"] is True
