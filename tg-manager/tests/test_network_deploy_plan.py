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


def test_miniapp_opens_original_receipt_after_losing_launch_response():
    import subprocess
    from tests.miniapp_source import js_function

    harness = r"""
const assert = require('node:assert/strict');
let TK = 'owner', _currentNetId = 12, STACK = ['s-network-builder'];
let _netInventoryView = {token: TK}, netDeploySubmitting = false;
const path = '/api/miniapp/networks/12';
const approval = {account_id: 31, approval: 'signed'};
const plan = {ready:true, requires_account:true, executor:{id:31,label:'Исполнитель'}, approval:'signed'};
let netDeployPreview = {projectId:12, plan};
const document = {getElementById: () => ({dataset:{}})};
let consent = true, outcome, calls = [], opened = [], active = [], notices = [];
const askConfirm = async () => consent;
const openOpDetail = id => opened.push(id);
const setNetActiveLaunch = value => active.push(value.id);
const toast = message => notices.push(message);
const errRu = e => e.message;
async function api(url, opts = {}) {
    calls.push([url, opts.method, opts.body && JSON.parse(opts.body)]);
    if (url === path + '/deploy' && outcome !== 'normal') throw Error('Connection lost');
    if (url === path && !plan.requires_account) return {id:12, active_launch:{id:'777'}};
    if (url === path + '/deploy_receipt') {
        if (outcome === 'miss') throw Error('Not found');
        if (outcome === 'switched') _netInventoryView = {token:TK};
        return {operation_id:'9007199254740993', in_flight:outcome === 'active'};
    }
    return {operation_id:'123'};
}
function reset(value) {
    outcome = value;
    calls = []; opened = []; active = []; notices = [];
}
"""
    probe = r"""
(async () => {
    for (const value of ['done', 'active', 'miss', 'switched', 'normal']) {
        reset(value);
        await deployNet();
        assert.deepEqual(calls[0], [path+'/deploy','POST',approval]);
        if (value === 'normal') {
            assert.equal(calls.length, 1);
            assert.deepEqual(opened, ['123']);
            continue;
        }
        assert.deepEqual(calls.slice(1), [[path+'/deploy_receipt','POST',approval]]);
        if (value === 'done' || value === 'active') {
            assert.deepEqual(opened, ['9007199254740993']);
            assert.deepEqual(active, value === 'active' ? ['9007199254740993'] : []);
            assert.deepEqual(notices, []);
        } else {
            assert.deepEqual(opened, []);
            assert.equal(notices.length, value === 'miss' ? 1 : 0);
        }
        assert.equal(netDeploySubmitting, false);
    }
    reset('cancel');
    consent = false;
    await deployNet();
    assert.deepEqual(calls, []);
    consent = true;
    reset('legacy');
    plan.requires_account = false;
    await deployNet();
    assert.deepEqual(calls.map(([url])=>url), [path+'/deploy', path]);
    assert.deepEqual(active,['777']);
})().catch(e => { console.error(e); process.exit(1); });
"""
    subprocess.run(["node", "-e", harness + js_function("deployNet") + "\n" + probe], check=True)
