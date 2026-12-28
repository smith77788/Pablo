"""Слушатель входящих, ферма и операции работают с аккаунтом одновременно.

Жалоба владельца 28.12.2026: «Нужно сделать так, чтобы все операции
исполнялись и никто никого не держал… Должна быть своеобразная
мультизадачность». Что было:

  * операция #2794 «Проверка · аккаунтов: 32»: «Не допущены к проверке: 31 из
    32». Слушатель входящих держал 31 аккаунт владельца исключительно, часами,
    и не уступал ни одной операции;
  * отлёжка фермы #2764: 74 отказа в аренде за прогон, а сама ферма держала
    аккаунт-создатель всю серию постов, вместе с паузами по 15–60 секунд.

Теперь в режиме совместной работы слушатель держит аккаунт ДОЛЕЙ на общем
подключении: операции присоединяются к нему, как к аккаунту другой операции,
а аренда снимается, только когда отпустил последний. Ферма берёт аккаунт на
время одной публикации и паузы идёт без него. Простаивающее подключение без
держателей отдаётся проверке сразу.
"""
from __future__ import annotations

import asyncio

import pytest

from services import op_worker as ow
from services import resource_farm_ops as rfo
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


async def _in_op(op_id, coro_fn):
    tok = ow._current_op.set(op_id)
    try:
        return await coro_fn()
    finally:
        ow._current_op.reset(tok)


@pytest.mark.asyncio
async def test_operation_joins_an_account_the_listener_holds():
    assert await ow.claim_listener_share(7)
    got = await ow._claim_available_accounts(2794, _accs(7), owner_id=5)
    assert [a["id"] for a in got] == [7], "операция обязана получить аккаунт слушателя"
    assert ow._op_shares[7] == 2
    # Операция закончилась — слушатель по-прежнему держит аккаунт и аренду.
    await ow.release_operation_accounts(2794)
    assert ow.is_account_in_use(7)
    await ow.release_listener_share(7)
    assert not ow.is_account_in_use(7) and ow._op_shares == {}


@pytest.mark.asyncio
async def test_single_account_claim_of_an_executor_joins_the_listener():
    """Ферма и другие исполнители берут аккаунт через try_claim_account."""
    assert await ow.claim_listener_share(7)
    assert await _in_op(2764, lambda: ow.try_claim_account(7))
    await _in_op(2764, lambda: ow.release_accounts([7]))
    assert ow.is_account_in_use(7), "отпуск операции не снимает аккаунт со слушателя"
    assert ow._op_shares[7] == 1


@pytest.mark.asyncio
async def test_listener_joins_an_account_an_operation_holds():
    await ow._claim_available_accounts(10, _accs(7), owner_id=5)
    assert await ow.claim_listener_share(7), "слушатель не ждёт конца операции"
    await ow.release_listener_share(7)
    assert ow.is_account_in_use(7), "аккаунт остаётся у операции"
    await ow.release_operation_accounts(10)
    assert not ow.is_account_in_use(7)


@pytest.mark.asyncio
async def test_without_shared_mode_listener_stays_exclusive():
    ss.force(False)
    assert await ow.claim_listener_share(7)
    got = await ow._claim_available_accounts(2794, _accs(7), owner_id=5)
    assert got == []
    await ow.release_listener_share(7)
    assert not ow.is_account_in_use(7)


@pytest.mark.asyncio
async def test_idle_connection_is_handed_to_a_waiting_check():
    class _Client:
        connected = True

        def is_connected(self):
            return self.connected

        async def disconnect(self):
            self.connected = False

    made = []

    async def _connect():
        made.append(_Client())
        return made[-1]

    h = ss.SharedClient("s:idle", 7, _connect, _Client)
    await h.connect()
    await h.disconnect()
    assert ss.holders("s:idle") == 1 or made[0].connected
    # Держателей нет, подключение только досиживает простой: проверка его
    # получает сразу, без ожидания FLEET_SHARED_IDLE_SEC.
    assert await ss.yield_soft("s:idle") is True
    assert not made[0].connected


def test_farm_takes_the_account_only_for_one_post(monkeypatch):
    from datetime import datetime, timezone
    from unittest.mock import AsyncMock

    held: set[int] = set()
    claims: list[int] = []
    held_during_pause: list[bool] = []

    async def _claim(acc_id):
        claims.append(acc_id)
        held.add(acc_id)
        return True

    async def _release(ids):
        held.difference_update(ids)

    async def _pause(pool, op_id, seconds, where):
        held_during_pause.append(7 in held)

    async def _post(pool, owner_id, acc, r, prof, rng):
        assert 7 in held, "публикация идёт под арендой"
        return "ok"

    monkeypatch.setattr(ow, "try_claim_account", _claim)
    monkeypatch.setattr(ow, "release_accounts", _release)
    monkeypatch.setattr(ow, "cancellable_pause", _pause)
    monkeypatch.setattr(ow, "_is_cancelled", AsyncMock(return_value=False))
    monkeypatch.setattr(rfo, "_post_one", _post)
    monkeypatch.setattr(rfo, "_journal_post", AsyncMock())
    monkeypatch.setattr(rfo, "effective", AsyncMock(return_value={}))
    monkeypatch.setattr(rfo, "_maintain", AsyncMock())
    monkeypatch.setattr(rfo, "_accounts", AsyncMock(return_value=[{"id": 7}]))
    monkeypatch.setattr(rfo.lifecycle, "run_requests", AsyncMock(
        return_value={"verified": 0, "repaired": 0, "repair_failed": 0}))
    when = datetime(2026, 12, 28, tzinfo=timezone.utc)

    class Pool:
        async def fetch(self, sql, *args):
            if "kind IN ('channel','group')" in sql and "next_post_at <= now()" in sql:
                return [{"id": i, "title": f"Канал {i}", "creator_acc_id": 7, "backup_acc_id": None,
                         "profile_id": None, "kind": "channel", "status": "ready", "tg_id": 100 + i,
                         "next_post_at": when, "updated_at": when, "last_error": None}
                        for i in (1, 2, 3)]
            return []

        async def fetchval(self, *a, **k):
            return None

        async def fetchrow(self, *a, **k):
            return None

        async def execute(self, *a, **k):
            return "UPDATE 1"

    asyncio.run(rfo.exec_tend(Pool(), None, 2764, 5, {}))
    assert claims == [7, 7, 7], "аккаунт берётся на каждый пост отдельно"
    assert held_during_pause == [False, False], "пауза между постами идёт без аренды"
    assert held == set()
