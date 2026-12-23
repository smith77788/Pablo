"""Доставки сетки контента идут через очередь операций (S1).

ЧТО МЕНЯЕТСЯ. Цикл сетки (content_mesh.run) публиковал посты источника в
каналы-цели мимо очереди: «Стоп», сторож застоя и журнал операции доставок не
видели, а отчёт о сбоях знал о них только по mesh_queue. Под рубильником
MESH_VIA_QUEUE (по умолчанию включён, 23.12) цикл ставит операцию content_mesh —
созревшие доставки одной сетки, — а исполнитель пишет строку журнала операции
на каждую доставку с кодом итога. Опрос источника остаётся в цикле: он ничего
не публикует.
"""
from __future__ import annotations

import asyncio
import inspect

from services import content_mesh as cm
from services import content_mesh_turn as drv
from services import operation_bus, operation_health, op_worker
from services import outcome_codes as oc


class _Pool:
    def __init__(self, mesh=True, items=(), live=False):
        self.mesh, self.items, self.live, self.executed = mesh, list(items), live, []

    async def fetchrow(self, sql, *args):
        return {"id": args[0]} if ("content_meshes" in sql and self.mesh) else None

    async def fetch(self, sql, *args):
        return self.items if "mesh_queue" in sql else []

    async def fetchval(self, sql, *args):
        return 1 if ("operation_queue" in sql and self.live) else None

    async def execute(self, sql, *args):
        self.executed.append((sql, args))
        return "OK"

    def journal(self):
        return [a for sql, a in self.executed if "INTO operation_log" in sql]


def test_the_switch_is_on_by_default_and_can_be_turned_off(monkeypatch):
    monkeypatch.delenv("MESH_VIA_QUEUE", raising=False)
    assert cm.via_queue() is True
    for off in ("0", "false", "off", "no"):
        monkeypatch.setenv("MESH_VIA_QUEUE", off)
        assert cm.via_queue() is False


def test_the_deliveries_are_a_registered_operation():
    meta = operation_bus.OP_REGISTRY["content_mesh"]
    assert meta["max_retries"] == 0 and meta["min_plan"] == "free"
    assert op_worker.handler_for("content_mesh") is op_worker._dispatch_content_mesh


def test_each_delivery_is_journaled_with_its_code(monkeypatch):
    outs = iter([
        {"status": "ok", "code": oc.OK, "reason": "", "account_id": 5, "target": "@a"},
        {"status": "skip", "code": oc.DEFERRED, "reason": "занят", "account_id": 5, "target": "@b"},
        {"status": "error", "code": oc.WRITE_FORBIDDEN, "reason": "нет прав", "account_id": 5,
         "target": "@c"},
    ])

    async def fake_delivery(pool, item):
        return next(outs)

    async def no_sleep(_):
        return None

    monkeypatch.setattr(cm, "_process_delivery", fake_delivery)
    monkeypatch.setattr(drv.asyncio, "sleep", no_sleep)
    pool = _Pool(items=[{"id": 1}, {"id": 2}, {"id": 3}])
    res = asyncio.run(drv.exec_content_mesh(pool, None, 9, 42, {"mesh_id": 3}))
    rows = pool.journal()
    assert [(r[1], r[2], r[3], r[6]) for r in rows] == [
        (1, "@a", "ok", oc.OK), (2, "@b", "skip", oc.DEFERRED), (3, "@c", "error", oc.WRITE_FORBIDDEN)]
    assert (res["ok"], res["failed"], res["skipped"]) == (1, 1, 1)
    assert res["status"] == "done" and res["notify_owner"] is False


def test_a_foreign_mesh_gets_nothing():
    res = asyncio.run(drv.exec_content_mesh(_Pool(mesh=False), None, 9, 42, {"mesh_id": 3}))
    assert res["ok"] == 0 and res["failed"] == 0


def test_every_exit_of_a_delivery_names_its_outcome():
    src = inspect.getsource(cm._process_delivery)
    assert "return\n" not in src.replace("return _res", "")
    assert src.count("return _res(") >= 12


def test_the_loop_enqueues_one_operation_per_mesh(monkeypatch):
    calls = []

    async def fake_submit(pool, owner_id, op_type, params, **kw):
        calls.append((owner_id, op_type, params))
        return 77

    monkeypatch.setattr(operation_bus, "submit", fake_submit)
    assert asyncio.run(cm.enqueue_deliveries(_Pool(), 3, 42)) == 77
    assert calls == [(42, "content_mesh", {"mesh_id": 3, "scheduled": True})]
    assert asyncio.run(cm.enqueue_deliveries(_Pool(live=True), 3, 42)) is None


def test_failure_report_drops_the_mesh_block_once_it_is_in_the_queue(monkeypatch):
    rows = [{"engine": "content_mesh", "ok": 3, "failed": 1, "error": "x"},
            {"engine": "activity", "ok": 1, "failed": 0, "error": None}]
    monkeypatch.delenv("CHAT_WARMUP_VIA_QUEUE", raising=False)
    monkeypatch.setenv("ACTIVITY_VIA_QUEUE", "0")
    monkeypatch.setenv("MESH_VIA_QUEUE", "0")
    assert {r["engine"] for r in operation_health.background(rows)} == {"content_mesh", "activity"}
    monkeypatch.delenv("MESH_VIA_QUEUE")
    assert {r["engine"] for r in operation_health.background(rows)} == {"activity"}
