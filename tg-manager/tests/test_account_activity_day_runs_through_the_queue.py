"""День активности в своих ресурсах идёт через очередь операций (S1).

ЧТО МЕНЯЕТСЯ. Фоновый цикл активности (activity_engine.run_activity_loop) раз
в сутки обходил свои каналы аккаунтами мимо очереди: «Стоп», сторож застоя и
журнал операции его не видели, а отчёт о сбоях знал о нём только по
resource_activity_log. Под рубильником ACTIVITY_VIA_QUEUE (по умолчанию
включён с 23.12) цикл ставит операцию resource_activity — один день сессии, — а
исполнитель пишет строку журнала операции на каждое действие с кодом итога.
"""
from __future__ import annotations

import asyncio
import inspect

from services import activity_engine as ae
from services import activity_turn as drv
from services import operation_bus, operation_health, op_worker
from services import outcome_codes as oc


class _Pool:
    def __init__(self, session=None, live=False):
        self.session, self.live, self.executed = session, live, []

    async def fetchrow(self, sql, *args):
        return self.session if "resource_activity_sessions" in sql else None

    async def fetchval(self, sql, *args):
        return 1 if ("operation_queue" in sql and self.live) else None

    async def execute(self, sql, *args):
        self.executed.append((sql, args))
        return "OK"

    def journal(self):
        return [a for sql, a in self.executed if "INTO operation_log" in sql]


SESSION = {"id": 3, "owner_id": 42, "status": "active", "account_ids": [7], "current_day": 2}


def test_the_switch_is_on_by_default_and_can_be_turned_off(monkeypatch):
    monkeypatch.delenv("ACTIVITY_VIA_QUEUE", raising=False)
    assert ae.via_queue() is True
    for off in ("0", "false", "off", "no"):
        monkeypatch.setenv("ACTIVITY_VIA_QUEUE", off)
        assert ae.via_queue() is False


def test_the_day_is_a_registered_operation():
    meta = operation_bus.OP_REGISTRY["resource_activity"]
    assert meta["max_retries"] == 0 and meta["min_plan"] == "free"
    assert op_worker.handler_for("resource_activity") is op_worker._dispatch_resource_activity


def test_each_action_is_journaled_with_its_code(monkeypatch):
    async def fake_day(pool, session, journal=None, **kw):
        await journal(7, "send_reaction", "@own", True, None)
        await journal(7, "send_comment", "@own", False, "A wait of 30 seconds is required")
        return {"actions_ok": 1, "actions_fail": 1, "completed": False}

    monkeypatch.setattr(ae, "run_resource_activity_session", fake_day)
    pool = _Pool(session=dict(SESSION))
    res = asyncio.run(drv.exec_resource_activity(pool, None, 9, 42, {"session_id": 3}))
    ok, bad = pool.journal()
    assert ok[:3] == (9, 1, "@own") and ok[3] is True and ok[5:] == (7, oc.OK)
    assert bad[1] == 2 and bad[3] is False and bad[6] == oc.FLOOD_WAIT
    assert res["status"] == "done" and (res["ok"], res["failed"]) == (1, 1)
    assert res["notify_owner"] is False


def test_a_paused_session_gets_no_day(monkeypatch):
    async def boom(*a, **k):
        raise AssertionError("день остановленной сессии не играется")

    monkeypatch.setattr(ae, "run_resource_activity_session", boom)
    res = asyncio.run(drv.exec_resource_activity(_Pool(session={**SESSION, "status": "paused"}),
                                                 None, 9, 42, {"session_id": 3}))
    assert res["ok"] == 0 and "остановлена" in res["summary"]


def test_the_loop_enqueues_one_day_per_session(monkeypatch):
    calls = []

    async def fake_submit(pool, owner_id, op_type, params, **kw):
        calls.append((owner_id, op_type, params))
        return 77

    monkeypatch.setattr(operation_bus, "submit", fake_submit)
    assert asyncio.run(ae.enqueue_day(_Pool(), dict(SESSION))) == 77
    assert calls == [(42, "resource_activity", {"session_id": 3, "scheduled": True})]
    assert asyncio.run(ae.enqueue_day(_Pool(live=True), dict(SESSION))) is None


def test_the_journal_status_words_are_the_readers_words():
    src = inspect.getsource(drv)
    assert "THEN 'ok' ELSE 'error' END" in src


def test_failure_report_drops_the_activity_block_once_it_is_in_the_queue(monkeypatch):
    rows = [{"engine": "activity", "ok": 3, "failed": 1, "error": "x"},
            {"engine": "content_mesh", "ok": 1, "failed": 0, "error": None}]
    monkeypatch.setenv("ACTIVITY_VIA_QUEUE", "0")
    monkeypatch.delenv("CHAT_WARMUP_VIA_QUEUE", raising=False)
    monkeypatch.setenv("MESH_VIA_QUEUE", "0")
    assert {r["engine"] for r in operation_health.background(rows)} == {"activity", "content_mesh"}
    monkeypatch.setenv("ACTIVITY_VIA_QUEUE", "1")
    assert {r["engine"] for r in operation_health.background(rows)} == {"content_mesh"}
