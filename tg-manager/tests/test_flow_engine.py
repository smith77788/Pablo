"""«🧩 Конструктор»: каталог узлов, проверка схемы, подстановка данных.

Чистые функции services/flow_engine.py и services/flow_runtime.py — без базы.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from services import flow_engine as fe


def _g(nodes, edges=()):
    return {"nodes": list(nodes), "edges": list(edges)}


def _node(nid, ntype, **params):
    return {"id": nid, "type": ntype, "x": 0, "y": 0, "params": params}


def test_every_node_has_russian_label_and_known_field_kinds():
    kinds = {"text", "textarea", "number", "select", "bot", "workflow", "operation", "optype"}
    for key, spec in fe.NODE_TYPES.items():
        assert spec["group"] in fe.GROUPS, key
        assert spec["label"] and spec["ico"], key
        for f in spec["fields"]:
            assert f["kind"] in kinds, (key, f)
            if f["kind"] == "select":
                assert f["default"] in [o[0] for o in f["options"]], (key, f["key"])


def test_catalog_offers_every_bus_event():
    from services.automation_events import EVENT_LABELS
    ev = next(n for n in fe.catalog()["nodes"] if n["type"] == "trigger.event")
    opts = next(f for f in ev["fields"] if f["key"] == "event")["options"]
    assert [o[0] for o in opts] == list(EVENT_LABELS)


def test_actions_have_error_output_triggers_do_not():
    assert fe.outputs_of("act.notify") == ["main", "error"]
    assert fe.outputs_of("logic.if") == ["yes", "no", "error"]
    assert fe.outputs_of("trigger.event") == ["main"]


def test_validate_cleans_params_and_drops_duplicate_edges():
    g = fe.validate_graph(_g(
        [_node("n1", "trigger.schedule", mode="every", minutes="2", junk="x"),
         _node("n2", "logic.delay", minutes=999999),
         _node("n3", "act.deal", stage="nope", title="Т" * 5000)],
        [{"from": "n1", "to": "n2"}, {"from": "n1", "out": "main", "to": "n2"},
         {"from": "n2", "out": "main", "to": "n3"}]))
    p1, p2, p3 = (n["params"] for n in g["nodes"])
    assert p1 == {"mode": "every", "at": "09:00", "minutes": 5}
    assert p2["minutes"] == 43200
    assert p3["stage"] == "lead" and len(p3["title"]) == fe.MAX_TEXT
    assert len(g["edges"]) == 2


@pytest.mark.parametrize("graph,msg", [
    (_g([_node("n1", "trigger.manual"), _node("n2", "nope")]), "модуля"),
    (_g([_node("n1", "trigger.manual"), _node("n1", "act.notify")]), "одним номером"),
    (_g([_node("n1", "trigger.manual"), _node("n2", "trigger.event")],
        [{"from": "n1", "to": "n2"}]), "запуска"),
    (_g([_node("n1", "trigger.manual"), _node("n2", "act.notify")],
        [{"from": "n1", "out": "yes", "to": "n2"}]), "выхода"),
    (_g([_node("n1", "act.notify")], [{"from": "n1", "to": "n9"}]), "которого нет"),
    (_g([_node("n1", "act.notify")], [{"from": "n1", "to": "n1"}]), "сам с собой"),
    (_g([_node(f"n{i}", "act.notify") for i in range(fe.MAX_NODES + 1)]), "не больше"),
    ("{не json", "повреждена"),
])
def test_validate_refuses_broken_graphs_in_russian(graph, msg):
    with pytest.raises(ValueError, match=msg):
        fe.validate_graph(graph)


def test_problems_explain_what_blocks_activation():
    g = fe.validate_graph(_g([_node("n1", "act.http", url="ftp://x")]))
    probs = fe.problems(g)
    assert any("Нет узла запуска" in p for p in probs)
    assert any("ни с чем не связан" in p for p in probs)
    assert any("https://" in p for p in probs)
    ok = fe.validate_graph(_g(
        [_node("n1", "trigger.event", event="order.created"),
         _node("n2", "act.notify", text="Заказ {{event.title}}")],
        [{"from": "n1", "to": "n2"}]))
    assert fe.problems(ok) == []


def test_templates_are_valid_and_connected():
    for key in fe.TEMPLATES:
        g = fe.template_graph(key)
        assert g["nodes"] and g["edges"], key
        probs = fe.problems(g)
        # Шаблону «утро» нужен свой адрес — его владелец впишет сам.
        assert all("https://" in p for p in probs), (key, probs)
    assert fe.template_graph("")["nodes"][0]["type"] == "trigger.manual"


def test_render_reads_event_vars_and_node_outputs():
    ctx = {"event_type": "order.created", "chat_id": 42,
           "event": {"amount": 1500, "items": [{"name": "Чай"}]},
           "vars": {"vip": "да"}, "nodes": {"n3": {"body": {"ok": True}}}}
    assert fe.render("{{amount}} {{event.amount}}", ctx) == "1500 1500"
    assert fe.render("{{ chat_id }}/{{vars.vip}}/{{vip}}", ctx) == "42/да/да"
    assert fe.render("{{event.items.0.name}} {{n3.body.ok}}", ctx) == "Чай да"
    assert fe.render("{{n3.body}}", ctx) == '{"ok": true}'
    assert fe.render("{{нет.такого}}!", ctx) == "!"


@pytest.mark.parametrize("left,op,right,want", [
    ("1500", "gt", "1000", True), ("1 500,5", "gt", "1500", True), ("abc", "gt", "1", False),
    ("Won", "eq", "won", True), ("10.0", "eq", "10", True), ("a", "ne", "b", True),
    ("Хочу купить чай", "contains", "КУПИТЬ", True), ("", "filled", "", False),
    ("  ", "empty", "", True), ("x", "contains", "", False),
])
def test_condition(left, op, right, want):
    assert fe.check_condition(left, op, right) is want


def test_every_slot_changes_once_per_window():
    base = 1_700_000_000
    assert fe.every_slot(base, 60) == fe.every_slot(base + 59, 60) or \
        fe.every_slot(base + 59, 60) == fe.every_slot(base, 60) + 1
    assert fe.every_slot(base + 3600, 60) == fe.every_slot(base, 60) + 1
    assert fe.every_slot(base, 1) == fe.every_slot(base, 5), "меньше пяти минут не бывает"


def test_event_trigger_matches_type_and_bot():
    from services import flow_runtime as fr
    node = {"type": "trigger.event", "params": {"event": "order.created", "bot_id": 7}}
    assert fr.event_trigger_matches(node, {"event_type": "order.created", "bot_id": 7})
    assert not fr.event_trigger_matches(node, {"event_type": "order.created", "bot_id": 8})
    assert not fr.event_trigger_matches(node, {"event_type": "payment.received", "bot_id": 7})
    anybot = {"type": "trigger.event", "params": {"event": "order.created", "bot_id": None}}
    assert fr.event_trigger_matches(anybot, {"event_type": "order.created", "bot_id": None})


def test_queue_waits_for_delay():
    from services import flow_runtime as fr
    now = datetime.now(timezone.utc)
    later = (now + timedelta(minutes=5)).isoformat()
    q = [{"node": "a", "at": later}, {"node": "b", "at": None}]
    assert fr._ready_index(q, now) == 1
    assert fr._ready_index(q[:1], now) is None
    assert fr._next_at(q[:1]).isoformat() == later
    ctx = fr.initial_ctx("deal.created", {"deal_id": 5}, 1, 2)
    assert ctx["deal_id"] == 5 and ctx["bot_id"] == 1 and ctx["vars"] == {}


def test_operation_trigger_matches_type_and_outcome():
    g = fe.validate_graph({"nodes": [
        {"id": "n1", "type": "trigger.operation", "x": 0, "y": 0,
         "params": {"op_type": "mass_invite", "outcome": "problem"}},
        {"id": "n2", "type": "trigger.operation", "x": 0, "y": 0,
         "params": {"op_type": "DROP TABLE", "outcome": "чужое"}},
    ], "edges": []})
    picky, loose = g["nodes"]
    assert fe.operation_trigger_matches(picky, "mass_invite", "failed")
    assert fe.operation_trigger_matches(picky, "mass_invite", "partial")
    assert not fe.operation_trigger_matches(picky, "mass_invite", "done")
    assert not fe.operation_trigger_matches(picky, "parse_audience", "failed")
    # Мусор в параметрах сводится к «любая операция, любой итог».
    assert loose["params"] == {"op_type": "", "outcome": "any"}
    assert fe.operation_trigger_matches(loose, "parse_audience", "cancelled")
    assert not fe.operation_trigger_matches(loose, "parse_audience", "running")
    assert fe.outcome_statuses("done") == {"done"}
