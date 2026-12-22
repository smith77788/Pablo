"""Почему менеджер продаж на аккаунте молчит — видно, а не угадывается.

Живая проверка 22.12: менеджер назначен аккаунту, клиент написал, ответа нет,
и во «Входящих» пусто. Слушатель не получил аккаунт у арбитра (его держала
другая работа) и не оставил об этом ни строки: отказ захвата не писался в
журнал, «listening» на экране менеджера показывал желание слушать, а не
подключение, а `answer()` без живого клиента выходил молча.

Теперь отказ, подключение и сбой пишутся в tg_accounts (schema_v502) при
смене состояния, с причиной словами: кто держит аккаунт.
"""
from __future__ import annotations

import asyncio
import logging

import pytest

from services import account_sales as acs
from services import audience_listener as al
from services import op_worker as opw

ACC = 4242


class _Pool:
    def __init__(self, names=None):
        self.writes: list[tuple] = []
        self.names = names or {}

    async def execute(self, sql, *a):
        self.writes.append((sql, a))
        return "UPDATE 1"

    async def fetch(self, sql, *a):
        if "operation_queue" in sql:
            return [{"id": i, "name": n} for i, n in self.names.items() if i in a[0]]
        return []


@pytest.fixture(autouse=True)
def _clean_state():
    al._last_state.clear()
    yield
    al._last_state.clear()
    opw._operation_account_locks.pop(901, None)
    opw._accounts_in_use.discard(ACC)


def _states(pool):
    return [(a[1], a[2]) for sql, a in pool.writes if "listener_state" in sql]


def test_a_refused_claim_names_the_operation_that_holds_the_account(monkeypatch):
    async def _refuse(acc_id):
        return False
    monkeypatch.setattr(opw, "try_claim_account", _refuse)
    opw._operation_account_locks[901] = {ACC}
    opw._accounts_in_use.add(ACC)
    pool = _Pool({901: "Плановая проверка ограничений"})

    assert asyncio.run(al._start_one(pool, None, ACC)) is False
    assert _states(pool) == [
        ("waiting", "занят операцией #901 «Плановая проверка ограничений»")]
    # Следующий проход через минуту с тем же держателем БД не трогает.
    asyncio.run(al._start_one(pool, None, ACC))
    assert len(_states(pool)) == 1


def test_a_background_holder_is_named_too(monkeypatch):
    async def _refuse(acc_id):
        return False
    monkeypatch.setattr(opw, "try_claim_account", _refuse)
    opw._accounts_in_use.add(ACC)
    pool = _Pool()
    asyncio.run(al._start_one(pool, None, ACC))
    assert _states(pool) == [("waiting", "занят фоновой работой (прогрев или проверка)")]


def test_a_failed_connect_is_written_without_the_exception_text(monkeypatch):
    async def _claim(acc_id):
        return True

    async def _release(ids):
        return None
    monkeypatch.setattr(opw, "try_claim_account", _claim)
    monkeypatch.setattr(opw, "release_accounts", _release)
    from database import db

    async def _acc(pool, acc_id):
        raise RuntimeError("socks5://user:secret@10.0.0.1:1080 отказал")
    monkeypatch.setattr(db, "get_account_for_telethon", _acc)
    pool = _Pool()
    assert asyncio.run(al._start_one(pool, None, ACC)) is False
    (state, reason), = _states(pool)
    assert state == "failed" and "secret" not in reason and "RuntimeError" in reason


def test_the_reason_words_for_known_failures():
    assert al._failure_reason(asyncio.TimeoutError()) == "Telegram не ответил за 15 секунд"
    assert al._failure_reason(RuntimeError("сессия не авторизована")) == "сессия не авторизована"


def test_the_manager_screen_gets_the_reception_state():
    row = {"listener_state": "waiting", "listener_reason": "занят операцией #9",
           "listener_state_at": None, "listener_connected_at": None}
    got = acs._reception(row)
    assert got["reception"] == "waiting" and got["reception_reason"] == "занят операцией #9"
    assert acs._reception({})["reception"] is None


def test_an_answer_without_a_live_client_is_logged(monkeypatch, caplog):
    monkeypatch.setattr(al, "client_for", lambda acc_id: None)

    class _Ev:
        chat_id = 55
        sender_id = 55
    with caplog.at_level(logging.WARNING, logger=acs.log.name):
        assert asyncio.run(acs.answer(None, None, 1, ACC, _Ev(), None, "привет",
                                      is_private=True)) is None
    assert any("нет живого подключения" in r.getMessage() for r in caplog.records)
