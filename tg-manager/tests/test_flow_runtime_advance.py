"""«🧩 Конструктор»: исполнитель ведёт прогон по схеме.

Ветки условия, переменные, пауза, выход «ошибка» и предел шагов — на
поддельной базе: исполнитель пишет состояние прогона одним UPDATE, его и
проверяем.
"""
from __future__ import annotations

import asyncio
import json

import pytest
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


class _GuardPool(_Pool):
    def __init__(self, seen):
        super().__init__()
        self.seen = seen
        self.sql = []

    async def fetchval(self, sql, *args):
        self.sql.append((sql, args))
        return self.seen


def test_mass_node_runs_at_most_once_an_hour():
    """Расписание «каждые 5 минут → рассылка» не должно слать рассылку по кругу."""
    node = {"id": "n4", "type": "act.broadcast"}
    run = {"id": 3, "flow_id": 9, "is_test": False}
    with pytest.raises(fr.NodeError, match="меньше 60 минут"):
        asyncio.run(fr._mass_guard(_GuardPool(1), run, node))
    pool = _GuardPool(None)
    asyncio.run(fr._mass_guard(pool, run, node))
    sql, args = pool.sql[0]
    assert "node_log @>" in sql and json.loads(args[3]) == [{"node": "n4", "status": "ok"}]
    # «Выполнить» владельца — его явное действие, предохранитель не мешает.
    test_pool = _GuardPool(1)
    asyncio.run(fr._mass_guard(test_pool, {**run, "is_test": True}, node))
    assert test_pool.sql == []


def test_repeat_operation_refuses_foreign_and_running_ops():
    pytest.importorskip("asyncpg")

    class P:
        def __init__(self, row):
            self.row = row

        async def fetchrow(self, sql, *args):
            assert "owner_id=$2" in sql and args == (77, 5)
            return self.row

    with pytest.raises(fr.NodeError, match="не найдена"):
        asyncio.run(fr.repeat_operation(P(None), 5, 77))
    running = {"op_type": "mass_invite", "params": "{}", "label": "", "status": "running",
               "total_items": 3, "error_msg": None, "stop_confirmed": False,
               "receipt_pending": False, "review_required": False}
    with pytest.raises(fr.NodeError, match="ещё идёт"):
        asyncio.run(fr.repeat_operation(P(running), 5, 77))


def test_mass_nodes_need_their_settings():
    g = fe.validate_graph({"nodes": [
        _n("n1", "trigger.manual"), _n("n2", "act.broadcast", text=""),
        _n("n3", "act.repeat_op")],
        "edges": [{"from": "n1", "to": "n2"}, {"from": "n1", "to": "n3"}]})
    probs = " ".join(fe.problems(g))
    assert "не выбран бот" in probs and "пустой текст рассылки" in probs
    assert "не выбрана операция" in probs


class _OpsPool:
    """Поддельная база для разбора завершённых операций."""

    def __init__(self, cursor, flows, ops):
        self.cursor, self.flows, self.ops = cursor, flows, ops
        self.cursor_writes, self.runs = [], []

    async def fetchval(self, sql, *args):
        if "FROM automation_cursors" in sql:
            return self.cursor
        if "INSERT INTO flow_runs" in sql:
            self.runs.append(args)
            return len(self.runs)
        if "count(*) FROM flow_runs" in sql:
            return 0
        raise AssertionError(sql)

    async def execute(self, sql, *args):
        assert "automation_cursors" in sql
        self.cursor_writes.append(args[1])

    async def fetch(self, sql, *args):
        if "FROM flow_definitions" in sql:
            return self.flows
        if "FROM operation_queue" in sql:
            self.ops_args = args
            return self.ops
        raise AssertionError(sql)


def _op_flow(outcome="any", op_type=""):
    return {"id": 3, "owner_id": 5, "graph": fe.validate_graph({"nodes": [
        _n("n1", "trigger.operation", op_type=op_type, outcome=outcome),
        _n("n2", "act.notify", text="{{event.op_name}}: {{event.status_ru}}"),
    ], "edges": [{"from": "n1", "to": "n2"}]})}


def test_first_operation_scan_only_sets_cursor():
    pool = _OpsPool(None, [_op_flow()], [{"id": 1}])
    assert asyncio.run(fr.scan_operations(pool, now_ms=1000)) == 0
    assert pool.cursor_writes == [1000] and not pool.runs


def test_finished_operation_starts_matching_flow_once_per_op():
    ops = [{"id": 70, "owner_id": 5, "op_type": "mass_invite", "status": "failed",
            "label": "Инвайт в клуб", "done_items": 3, "total_items": 10,
            "error_msg": "FloodWait", "fin_ms": 900},
           {"id": 71, "owner_id": 5, "op_type": "mass_invite", "status": "done",
            "label": "", "done_items": 10, "total_items": 10, "error_msg": None, "fin_ms": 950}]
    pool = _OpsPool(500, [_op_flow(outcome="problem")], ops)
    assert asyncio.run(fr.scan_operations(pool, now_ms=1000)) == 1
    run = pool.runs[0]
    assert run[3] == "operation" and run[4] == 70
    ctx = json.loads(run[8])
    assert "Инвайт в клуб" not in json.dumps(ctx, ensure_ascii=False)
    assert "FloodWait" not in json.dumps(ctx)
    assert ctx["event"]["op_name"] == "Массовый инвайт участников в группы"
    assert ctx["operation_privacy_version"] == 1
    assert ctx["event"]["status_ru"] == "с ошибкой" and ctx["event"]["done"] == 3
    assert pool.ops_args[2] == 500 and pool.ops_args[3] == 1000
    assert pool.cursor_writes == [1000]


def test_no_operation_flows_moves_cursor_without_reading_queue():
    pool = _OpsPool(500, [], [])
    assert asyncio.run(fr.scan_operations(pool, now_ms=2000)) == 0
    assert pool.cursor_writes == [2000] and not hasattr(pool, "ops_args")
