"""«🧩 Конструктор»: исполнитель ведёт прогон по схеме.

Ветки условия, переменные, пауза, выход «ошибка» и предел шагов — на
поддельной базе: исполнитель пишет состояние прогона одним UPDATE, его и
проверяем.
"""
from __future__ import annotations

import asyncio
import json

from services import flow_engine as fe
from services import flow_runtime as fr


class _Pool:
    def __init__(self):
        self.updates = []

    async def execute(self, sql, *args):
        self.updates.append((sql, args))
        return "UPDATE 1"

    async def fetchval(self, sql, *args):
        return "Тест"


def _run(graph, queue, ctx=None):
    return {"id": 1, "flow_id": 9, "owner_id": 5, "graph_snapshot": graph,
            "queue": queue, "ctx": ctx or fr.initial_ctx("manual", {"amount": 1500}),
            "node_log": [], "steps": 1}


def _go(run, budget=60):
    pool = _Pool()
    asyncio.run(fr.advance(pool, None, None, run, budget=budget))
    final = pool.updates[-1][1]
    return {"status": final[1], "queue": json.loads(final[2]), "ctx": json.loads(final[3]),
            "log": json.loads(final[4]), "error": final[6]}


def _n(nid, ntype, **params):
    return {"id": nid, "type": ntype, "x": 0, "y": 0, "params": params}


def test_condition_picks_branch_and_vars_flow_on():
    g = fe.validate_graph({"nodes": [
        _n("n1", "trigger.manual"),
        _n("n2", "logic.if", value="{{amount}}", op="gt", compare="1000"),
        _n("n3", "logic.set", name="segment", value="крупный {{amount}}"),
        _n("n4", "logic.set", name="segment", value="мелкий"),
        _n("n5", "logic.if", value="{{vars.segment}}", op="contains", compare="крупный"),
    ], "edges": [
        {"from": "n1", "to": "n2"}, {"from": "n2", "out": "yes", "to": "n3"},
        {"from": "n2", "out": "no", "to": "n4"}, {"from": "n3", "to": "n5"},
    ]})
    out = _go(_run(g, [{"node": "n2", "at": None}]))
    assert out["status"] == "done"
    assert [e["node"] for e in out["log"]] == ["n2", "n3", "n5"]
    assert out["ctx"]["vars"]["segment"] == "крупный 1500"
    assert out["log"][-1]["out"] == "yes"


def test_delay_parks_the_run_until_its_time():
    g = fe.validate_graph({"nodes": [
        _n("n1", "trigger.manual"), _n("n2", "logic.delay", minutes=30),
        _n("n3", "logic.set", name="x", value="1"),
    ], "edges": [{"from": "n1", "to": "n2"}, {"from": "n2", "to": "n3"}]})
    out = _go(_run(g, [{"node": "n2", "at": None}]))
    assert out["status"] == "waiting"
    assert out["queue"][0]["node"] == "n3" and out["queue"][0]["at"]
    assert "x" not in out["ctx"]["vars"]


def test_error_output_catches_failure_otherwise_run_fails(monkeypatch):
    async def boom(pool, http, main_bot, run, node, ctx):
        if node["type"] == "act.http":
            raise fr.NodeError("сервис ответил кодом 500")
        return await real(pool, http, main_bot, run, node, ctx)
    real = fr.run_node
    monkeypatch.setattr(fr, "run_node", boom)
    nodes = [_n("n1", "trigger.manual"), _n("n2", "act.http", url="https://example.org"),
             _n("n3", "logic.set", name="why", value="{{error}}")]
    caught = fe.validate_graph({"nodes": nodes, "edges": [
        {"from": "n1", "to": "n2"}, {"from": "n2", "out": "error", "to": "n3"}]})
    out = _go(_run(caught, [{"node": "n2", "at": None}]))
    assert out["status"] == "done"
    assert out["ctx"]["vars"]["why"] == "сервис ответил кодом 500"
    plain = fe.validate_graph({"nodes": nodes, "edges": [{"from": "n1", "to": "n2"}]})
    out = _go(_run(plain, [{"node": "n2", "at": None}]))
    assert out["status"] == "failed"
    assert "HTTP-запрос" in out["error"] and "500" in out["error"]


def test_loop_is_stopped_by_step_limit():
    g = fe.validate_graph({"nodes": [
        _n("n1", "trigger.manual"), _n("n2", "logic.set", name="a", value="1"),
        _n("n3", "logic.set", name="b", value="2"),
    ], "edges": [{"from": "n1", "to": "n2"}, {"from": "n2", "to": "n3"},
                 {"from": "n3", "to": "n2"}]})
    run = _run(g, [{"node": "n2", "at": None}])
    for _ in range(fe.MAX_STEPS_PER_RUN // 60 + 2):
        pool = _Pool()
        asyncio.run(fr.advance(pool, None, None, run))
        if run["status"] == "failed":
            break
        run["steps"] = json.loads(json.dumps(pool.updates[-1][1][5]))
    assert run["status"] == "failed"
    assert "зациклилась" in run["error"]


def test_node_is_taken_off_the_queue_before_it_runs():
    """Необратимое отмечается до него: снятие узла с очереди пишется в базу
    раньше, чем узел исполняется."""
    g = fe.validate_graph({"nodes": [_n("n1", "trigger.manual"),
                                     _n("n2", "logic.set", name="a", value="1")],
                           "edges": [{"from": "n1", "to": "n2"}]})
    pool = _Pool()
    asyncio.run(fr.advance(pool, None, None, _run(g, [{"node": "n2", "at": None}])))
    first_sql, first_args = pool.updates[0]
    assert first_sql.startswith("UPDATE flow_runs SET queue=")
    assert json.loads(first_args[1]) == []
