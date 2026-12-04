"""Связки: чистый план развёртывания топологии + wiring эндпоинта/UI."""
from __future__ import annotations

import os

from services import network_builder
from tests.miniapp_source import api_source

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_plan_creates_missing_nodes_then_wires_when_bot_is_bound():
    nodes = [
        {"id": 1, "type": "channel", "label": "Новости", "object_id": None},
        {"id": 2, "type": "bot", "label": "Админ-бот", "object_id": 222},
        {"id": 3, "type": "group", "label": "Чат", "object_id": 555},  # уже существует
    ]
    edges = [
        {"from_id": 2, "to_id": 1, "type": "admin", "from_label": "Админ-бот", "to_label": "Новости"},
        {"from_id": 3, "to_id": 1, "type": "attach", "from_label": "Чат", "to_label": "Новости"},
    ]
    p = network_builder.plan_deployment(nodes, edges)
    assert p["create"] == 1          # только канал, остальные уже привязаны
    assert p["wire"] == 2
    # шаги: сперва create, потом wire
    kinds = [s["kind"] for s in p["steps"]]
    assert kinds == ["create", "wire", "wire"]
    assert p["factories"] == {"channel": 1}
    assert p["ready"] is True


def test_plan_all_existing_no_creates():
    nodes = [{"id": 1, "type": "channel", "label": "C", "object_id": 10}]
    edges = []
    p = network_builder.plan_deployment(nodes, edges)
    assert p["create"] == 0 and p["wire"] == 0
    assert p["ready"] is False        # нечего разворачивать


def test_plan_dangling_edge_not_ready():
    nodes = [{"id": 1, "type": "bot", "label": "B", "object_id": None}]
    edges = [{"from_id": 1, "to_id": 999, "type": "admin"}]  # 999 не существует
    p = network_builder.plan_deployment(nodes, edges)
    assert p["ready"] is False


def test_edge_action_text_uses_labels():
    nodes = [{"id": 1, "type": "bot", "label": "Бот", "object_id": 1},
             {"id": 2, "type": "channel", "label": "Канал", "object_id": 2}]
    edges = [{"from_id": 1, "to_id": 2, "type": "admin", "from_label": "Бот", "to_label": "Канал"}]
    p = network_builder.plan_deployment(nodes, edges)
    wire = [s for s in p["steps"] if s["kind"] == "wire"][0]
    assert "Бот" in wire["text"] and "Канал" in wire["text"]


def test_endpoint_and_ui_wired():
    api = api_source()
    assert "async def network_deploy_plan" in api
    assert '"/api/miniapp/networks/{net_id}/deploy_plan"' in api
    assert "plan_deployment" in api
    html = open(os.path.join(ROOT, "mini_app", "index.html"), encoding="utf-8").read()
    assert "function showNetDeployPlan" in html
    assert "/deploy_plan" in html


def test_manual_bot_stops_partial_launch_before_admin_edge():
    p = network_builder.plan_deployment(
        [{"id": 1, "type": "channel", "label": "Новости"},
         {"id": 2, "type": "bot", "label": "Помощник"}],
        [{"from_id": 2, "to_id": 1, "type": "admin"}],
    )
    assert p["ready"] is False
    assert p["create"] == 1 and p["wire"] == 0
    assert [b["code"] for b in p["blockers"]] == ["missing_bot_binding", "blocked_edge"]


def test_local_relationship_does_not_reach_worker():
    p = network_builder.plan_deployment(
        [{"id": 1, "type": "channel", "object_id": 10},
         {"id": 2, "type": "group", "object_id": 20}],
        [{"from_id": 2, "to_id": 1, "type": "ownership"}],
    )
    assert p["local_links"] == 1 and p["steps"] == []
    assert p["ready"] is False and not p["blockers"]


def test_wrong_discussion_pair_and_unimplemented_node_are_blocked():
    p = network_builder.plan_deployment(
        [{"id": 1, "type": "channel", "object_id": 10},
         {"id": 2, "type": "channel", "object_id": 20},
         {"id": 3, "type": "account", "label": "Без подключения"}],
        [{"from_id": 2, "to_id": 1, "type": "attach"}],
    )
    assert not p["ready"] and not p["steps"]
    assert [b["code"] for b in p["blockers"]] == ["unsupported_node", "blocked_edge"]
