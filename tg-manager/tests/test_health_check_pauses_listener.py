"""Регрессия: проверка аккаунтов не получала аккаунты, которые слушают входящие.

Скриншот владельца 28.12.2026, операция #2794 «Проверка · аккаунтов: 32»:
«Проверено 1 аккаунтов… Не допущены к проверке: 31 из 32 — не получили аренду».
У владельца 31 аккаунт из 32 на постоянном приёме входящих (audience_listener).
Слушатель держит сессию часами через тот же арбитр, что и операции, и не
уступает её. Проверка ждала 45 секунд и сдавалась, а итог называл слушателя
«другой операцией».

Теперь проверка ставит приём этих аккаунтов на паузу до захвата. Пауза живёт,
пока операция идёт; после неё обычный проход слушателя подключает их обратно.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone

import pytest

from services import audience_listener as al
from services import op_worker


class _Client:
    def __init__(self):
        self.disconnected = False

    def is_connected(self):
        return not self.disconnected

    async def disconnect(self):
        self.disconnected = True


class _Pool:
    """Отдаёт выборку двух аккаунтов владельца; остальное — пусто."""

    async def fetch(self, sql, *args):
        return [{"id": i, "owner_id": 42, "health_state_revision": 1, "session_str": f"s{i}",
                 "first_name": "", "phone": "", "username": "", "proxy_url": None}
                for i in (5, 9)]

    async def fetchval(self, *a, **k):
        return 0

    async def fetchrow(self, *a, **k):
        return None

    async def execute(self, *a, **k):
        return "UPDATE 0"


@pytest.fixture
def _listener(monkeypatch):
    saved_listening, saved_paused = dict(al._listening), dict(al._paused)
    al._listening.clear()
    al._paused.clear()
    released: list[int] = []

    async def _release(ids):
        released.extend(int(i) for i in ids)

    async def _note(*a, **k):
        return None

    saved_active = set(op_worker._active_op_ids)

    monkeypatch.setattr(op_worker, "release_accounts", _release)
    monkeypatch.setattr(al, "_note_state", _note)
    yield released
    op_worker._active_op_ids.clear()
    op_worker._active_op_ids.update(saved_active)
    al._listening.clear()
    al._listening.update(saved_listening)
    al._paused.clear()
    al._paused.update(saved_paused)


def test_health_check_takes_accounts_from_the_listener(monkeypatch, _listener):
    client = _Client()
    al._listening[5] = client
    seen = {}

    async def _claim(op_id, accounts, owner_id=None):
        # Момент захвата: слушатель уже отпустил аккаунт и не держит клиента.
        seen["listening"] = set(al._listening)
        seen["paused"] = set(al._paused)
        seen["released"] = list(_listener)
        return []

    monkeypatch.setattr(op_worker, "_claim_available_accounts", _claim)
    op_worker._active_op_ids.add(2794)
    result = asyncio.run(op_worker._exec_check_accounts_health(
        _Pool(), None, 2794, 42, {}, claimed_at=datetime.now(timezone.utc)))

    assert seen["listening"] == set()
    assert seen["paused"] == {5, 9}
    assert seen["released"] == [5]
    assert client.disconnected
    assert result["status"] == "requeue"
    assert al._pause_live(5)
    # Операция кончилась — пауза гаснет сама, слушатель снова может подключать.
    op_worker._active_op_ids.discard(2794)
    assert not al._pause_live(5) and not al._pause_live(9)


def test_paused_account_is_not_reconnected_by_listener_tick(monkeypatch, _listener):
    started: list[int] = []

    async def _wanted(pool):
        return {5, 9}

    async def _start(pool, bot, acc_id):
        started.append(acc_id)
        return True

    monkeypatch.setattr(al, "desired_accounts", _wanted)
    monkeypatch.setattr(al, "_start_one", _start)

    async def scenario():
        op_worker._active_op_ids.add(2794)
        await al.pause_for_check(None, 2794, [5])
        await al.tick(None, None)
        during = sorted(started)
        started.clear()
        op_worker._active_op_ids.discard(2794)
        await al.tick(None, None)
        return during, sorted(started)

    during, after = asyncio.run(scenario())
    assert during == [9]
    assert after == [5, 9]


def test_pause_lasts_while_any_check_runs(_listener):
    async def scenario():
        op_worker._active_op_ids.update({1, 2})
        await al.pause_for_check(None, 1, [5])
        await al.pause_for_check(None, 2, [5])
        op_worker._active_op_ids.discard(1)
        still = al._pause_live(5)
        op_worker._active_op_ids.discard(2)
        return still, al._pause_live(5)

    assert asyncio.run(scenario()) == (True, False)
    assert al._paused == {}
