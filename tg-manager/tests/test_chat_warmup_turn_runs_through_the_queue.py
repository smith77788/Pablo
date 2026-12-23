"""Ход прогрева в чатах идёт через очередь операций (S1, шаг 2).

ЧТО МЕНЯЕТСЯ. Прогрев в чатах крутил свой фоновый цикл мимо очереди: «Стоп»,
сторож застоя и журнал операции его не видели, а отчёт о сбоях знал о нём
только по отдельному журналу сессии. Теперь цикл — диспетчер: созревшей сессии
он ставит операцию chat_warmup (один ход), исполнитель играет ход и пишет
строку журнала операции с кодом итога.

Включается рубильником CHAT_WARMUP_VIA_QUEUE (по умолчанию включён с 23.12) —
вместе со сводной строкой прогрева в списке операций, иначе ходы засорят
список владельца.
"""
from __future__ import annotations

import asyncio

import pytest

from services import chat_warmup as cw
from services import operation_bus, operation_health, op_worker
from services import outcome_codes as oc
from services import chat_warmup_turn as drv


class _Pool:
    def __init__(self, session=None, live=False):
        self.session = session
        self.live = live
        self.executed: list[tuple] = []

    async def fetchrow(self, sql, *args):
        if "chat_warmup_sessions" in sql:
            return self.session
        return None

    async def fetchval(self, sql, *args):
        if "operation_queue" in sql:
            return 1 if self.live else None
        return None

    async def execute(self, sql, *args):
        self.executed.append((sql, args))
        return "OK"

    def journal(self):
        return [a for sql, a in self.executed if "INTO operation_log" in sql]


SESSION = {"id": 7, "owner_id": 42, "status": "active", "chat_ref": "@chat",
           "account_ids": [1, 2]}


def test_the_switch_is_on_by_default_and_can_be_turned_off(monkeypatch):
    monkeypatch.delenv("CHAT_WARMUP_VIA_QUEUE", raising=False)
    assert cw.via_queue() is True
    for off in ("0", "false", "off", "no"):
        monkeypatch.setenv("CHAT_WARMUP_VIA_QUEUE", off)
        assert cw.via_queue() is False


def test_the_turn_is_a_registered_operation():
    meta = operation_bus.OP_REGISTRY["chat_warmup"]
    # Повтора нет: упавший ход мог уже написать в чат, следующий поставит диспетчер.
    assert meta["max_retries"] == 0
    # Сессии прогрева тарифом не ограничены — ход не тратит квоту бесплатного тарифа.
    assert meta["min_plan"] == "free"
    assert op_worker.handler_for("chat_warmup") is op_worker._dispatch_chat_warmup


def test_a_played_turn_is_journaled_with_its_code(monkeypatch):
    async def fake_turn(pool, session):
        assert session["id"] == 7
        return {"status": "ok", "code": oc.OK, "reason": "", "account_id": 2, "kind": "reply"}

    monkeypatch.setattr(cw, "play_turn", fake_turn)
    pool = _Pool(session=dict(SESSION))
    res = asyncio.run(drv.exec_chat_warmup(pool, None, 99, 42, {"session_id": 7, "scheduled": True}))
    (row,) = pool.journal()
    assert row == (99, "@chat", "ok", "reply", 2, oc.OK)
    assert res["status"] == "done" and res["ok"] == 1 and res["notify_owner"] is False


@pytest.mark.parametrize("turn,status,counts", [
    ({"status": "skip", "code": oc.NOTHING_TO_SAY, "reason": "Новых сообщений нет",
      "account_id": 1, "kind": "turn"}, "skip", (0, 0, 1)),
    ({"status": "error", "code": oc.FLOOD_WAIT, "reason": "Telegram попросил паузу: 3 мин",
      "account_id": 1, "kind": "turn"}, "error", (0, 1, 0)),
])
def test_a_quiet_or_failed_turn_does_not_fail_the_operation(monkeypatch, turn, status, counts):
    async def fake_turn(pool, session):
        return dict(turn)

    monkeypatch.setattr(cw, "play_turn", fake_turn)
    pool = _Pool(session=dict(SESSION))
    res = asyncio.run(drv.exec_chat_warmup(pool, None, 5, 42, {"session_id": 7}))
    (row,) = pool.journal()
    assert row[2] == status and row[5] == turn["code"]
    # О сорванном ходе говорят журнал и отчёт о сбоях, а не уведомление на каждый ход.
    assert res["status"] == "done" and res["notify_owner"] is False
    assert (res["ok"], res["failed"], res["skipped"]) == counts


def test_a_stopped_session_gets_no_turn(monkeypatch):
    async def boom(pool, session):
        raise AssertionError("ход остановленной сессии играться не должен")

    monkeypatch.setattr(cw, "play_turn", boom)
    pool = _Pool(session={**SESSION, "status": "stopped"})
    res = asyncio.run(drv.exec_chat_warmup(pool, None, 5, 42, {"session_id": 7}))
    (row,) = pool.journal()
    assert row[2] == "skip" and row[5] == oc.SESSION_STOPPED
    assert res["ok"] == 0


def _submits(monkeypatch):
    calls = []

    async def fake_submit(pool, owner_id, op_type, params, **kw):
        calls.append((owner_id, op_type, params, kw))
        return 501

    monkeypatch.setattr(operation_bus, "submit", fake_submit)
    return calls


def test_dispatcher_enqueues_a_due_session(monkeypatch):
    calls = _submits(monkeypatch)

    async def ready(pool, session):
        return True, set()

    monkeypatch.setattr(cw, "preflight", ready)
    pool = _Pool()
    assert asyncio.run(cw.enqueue_turn(pool, dict(SESSION))) == 501
    ((owner, op_type, params, kw),) = calls
    assert (owner, op_type) == (42, "chat_warmup")
    # Плановый ход: владельцу о нём не пишут, как о такте фермы.
    assert params == {"session_id": 7, "scheduled": True}
    # Следующая постановка — по интенсивности сессии.
    assert any("last_run_at" in sql for sql, _ in pool.executed)


def test_dispatcher_does_not_stack_turns(monkeypatch):
    calls = _submits(monkeypatch)
    pool = _Pool(live=True)
    assert asyncio.run(cw.enqueue_turn(pool, dict(SESSION))) is None
    assert calls == []


def test_a_turn_that_is_not_due_creates_no_operation(monkeypatch):
    calls = _submits(monkeypatch)
    pool = _Pool()
    # Вне часов работы: пропуск пишется в журнал сессии, операции нет.
    sess = {**SESSION, "active_from": 3, "active_to": 3}
    monkeypatch.setattr(cw, "in_work_hours", lambda *a, **k: False)
    assert asyncio.run(cw.enqueue_turn(pool, sess)) is None
    assert calls == []
    assert any("chat_warmup_log" in sql for sql, _ in pool.executed)


def test_failure_report_drops_the_warmup_block_once_it_is_in_the_queue(monkeypatch):
    rows = [{"engine": "chat_warmup", "ok": 3, "failed": 1, "error": "x"},
            {"engine": "activity", "ok": 1, "failed": 0, "error": None}]
    monkeypatch.setenv("CHAT_WARMUP_VIA_QUEUE", "0")
    monkeypatch.setenv("ACTIVITY_VIA_QUEUE", "0")
    assert {r["engine"] for r in operation_health.background(rows)} == {"chat_warmup", "activity"}
    monkeypatch.setenv("CHAT_WARMUP_VIA_QUEUE", "1")
    assert {r["engine"] for r in operation_health.background(rows)} == {"activity"}
