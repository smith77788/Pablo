"""Регрессия: разделы Network Builder и Workflows больше не 404/500.

Разрыв контракта: фронт звал plural REST (/networks, /networks/{id}/nodes,
/workflows/{id}, /workflows/{id}/steps), бэк регистрировал singular (/network,
/workflow/{id}) → все data-вызовы падали. Плюс workflow_list звал несуществующий
list_workflows → 500. Фикс: plural-эндпоинты поверх существующих движков/таблиц.
"""
from __future__ import annotations

import inspect
import os
from tests.miniapp_source import api_function, api_source

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _read(rel: str) -> str:
    with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
        return f.read()


def test_network_plural_routes_registered():
    api = api_source()
    for line in [
        'add_get("/api/miniapp/networks", networks_list)',
        'add_post("/api/miniapp/networks", network_create_plural)',
        'add_get("/api/miniapp/networks/{net_id}", network_detail_plural)',
        'add_post("/api/miniapp/networks/{net_id}/nodes", network_add_node)',
        'add_post("/api/miniapp/networks/{net_id}/edges", network_add_edge)',
        'add_delete("/api/miniapp/networks/nodes/{node_id}", network_delete_node)',
        'add_delete("/api/miniapp/networks/edges/{edge_id}", network_delete_edge)',
    ]:
        assert line in api, f"нет маршрута: {line}"
    # detail отдаёт форму графа (from_id/to_id/labels)
    from services.network_builder import project_detail

    seg = api_function("network_detail_plural")
    assert "project_detail(pool, uid, nid)" in seg
    builder = inspect.getsource(project_detail)
    assert '"from_id"' in builder and '"to_id"' in builder and '"from_label"' in builder
    assert "WHERE owner_id=$1 AND id=$2" in builder
    # delete узла/ребра owner-scoped (через instance владельца)
    dseg = api_function("network_delete_node")
    assert "detach_node(pool, uid, node_id)" in dseg


def test_workflow_plural_routes_and_list_fixed():
    # Обработчики сценариев переехали из mini_app_api.py в
    # services/mini_app_workflows.py: тот файл — 25 тысяч строк в одной
    # функции, и двенадцать маршрутов сценариев лежали в нём двумя кусками в
    # двух тысячах строк друг от друга. Проверка переехала следом.
    api = _read("services/mini_app_workflows.py")
    for line in [
        'add_post("/api/miniapp/workflows", workflow_create_plural)',
        'add_get("/api/miniapp/workflows/{wf_id}", workflow_detail_plural)',
        'add_patch("/api/miniapp/workflows/{wf_id}", workflow_toggle_plural)',
        'add_post("/api/miniapp/workflows/{wf_id}/steps", workflow_add_step)',
    ]:
        assert line in api, f"нет маршрута: {line}"
    # Удаление: один обработчик на оба маршрута — plural (его зовёт экран) и
    # singular. Раньше это были две разные реализации, и экран нажимал ту,
    # которая не отвязывала прогоны и отвечала успехом на чужой id.
    assert 'add_delete("/api/miniapp/workflows/{wf_id}", workflow_delete_any)' in api
    assert 'add_delete("/api/miniapp/workflow/{wf_id}", workflow_delete_any)' in api
    # workflow_list больше НЕ зовёт несуществующий list_workflows (был 500)
    lst = api_function("workflow_list")
    assert "list_workflows" not in lst
    assert "jsonb_array_length" in lst and "'active'" in lst
    # add_step отдаёт шаг движку: тот дописывает его в steps (или в черновик
    # включённого сценария) и проверяет словарём типов — шаг без type ронял
    # весь экран деталей.
    st = api_function("workflow_add_step")
    assert "_wf.append_step(" in st
    from services import workflow_engine as _wf
    eng = inspect.getsource(_wf.append_step)
    assert "validate_steps(" in eng and "already=len(steps)" in eng
