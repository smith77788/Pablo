"""Смена роли бота в мини-аппе больше не сбрасывает его кластер.

ОШИБКА. Окно «Роль бота» на экране сети шлёт одну роль, а ручка
`PUT /api/miniapp/bot/{bot_id}/role` читала кластер как
`body.get("cluster", "default")` — и записывала «default». Бот молча
выпадал из сетевых рассылок своей группы, и нигде об этом не говорилось
(docs/INTENT.md, замысел 8: «никакой лжи»).

Заодно сторожа на то, чего не хватало рядом: список кластеров, их размеры и
создание жили только в боте, а мини-апп давал вписать имя вслепую
(замысел 3).
"""
from __future__ import annotations

from pathlib import Path

from tests.miniapp_source import api_routes

ROOT = Path(__file__).resolve().parents[1]
BOTS = (ROOT / "services" / "mini_app_bots.py").read_text("utf-8")
CL = (ROOT / "services" / "mini_app_clusters.py").read_text("utf-8")
MESH = (ROOT / "mini_app" / "screens" / "app_mesh_intel.js").read_text("utf-8")
SHELL = (ROOT / "mini_app" / "screens" / "app_shell.js").read_text("utf-8")


def _fn(src: str, name: str) -> str:
    i = src.index(name)
    start = src.index("\n", i) + 1
    indent = len(src[:i].rsplit("\n", 1)[-1])
    out = []
    for line in src[start:].splitlines():
        if line.strip() and len(line) - len(line.lstrip()) <= indent:
            break
        out.append(line)
    return "\n".join(out)


def _js_fn(src: str, name: str) -> str:
    i = src.index(name)
    start = src.index("{", i)
    depth = 0
    for j in range(start, len(src)):
        if src[j] == "{":
            depth += 1
        elif src[j] == "}":
            depth -= 1
            if depth == 0:
                return src[i:j + 1]
    raise AssertionError(f"не нашёл конец функции {name}")


def test_кластер_не_подставляется_по_умолчанию() -> None:
    body = _fn(BOTS, "async def set_bot_role_api(")
    assert 'body.get("cluster", "default")' not in body, "это и была ошибка"
    assert 'body.get("cluster")' in body


def test_кластер_меняется_только_когда_его_прислали() -> None:
    body = _fn(BOTS, "async def set_bot_role_api(")
    assert "COALESCE($2, cluster)" in body
    assert "raw_cluster" in body


def test_пустая_строка_кластера_не_стирает_группу() -> None:
    body = _fn(BOTS, "async def set_bot_role_api(")
    assert "raw_cluster.strip()" in body
    assert "else None" in body


def test_окно_роли_шлёт_кластер_только_когда_его_выбрали() -> None:
    body = _js_fn(MESH, "async function saveNetRole(")
    assert "cluster ? {role, cluster} : {role}" in body


def test_кластер_выбирается_из_существующих_имён() -> None:
    body = _js_fn(MESH, "async function nrClusterMount(")
    assert "/api/miniapp/clusters" in body
    assert "оставить как есть" in body


def test_ручки_кластеров_зарегистрированы() -> None:
    routes = api_routes()
    assert "/api/miniapp/clusters" in routes
    assert "/api/miniapp/cluster" in routes
    assert "/api/miniapp/cluster/{name}" in routes


def test_список_кластеров_только_свой() -> None:
    body = _fn(CL, "async def clusters(")
    assert "m.added_by=$1" in body
    assert "FROM clusters WHERE owner_id=$1" in body


def test_опечатка_в_имени_названа_вслух() -> None:
    body = _fn(CL, "async def clusters(")
    assert '"declared"' in body
    js = _js_fn(MESH, "function clRender(")
    assert "похоже на опечатку" in js


def test_повторное_создание_не_ошибка() -> None:
    body = _fn(CL, "async def cluster_create(")
    assert "ON CONFLICT (owner_id, name) DO NOTHING" in body
    assert '"created"' in body


def test_удаление_сперва_отвязывает_ботов() -> None:
    body = _fn(CL, "async def cluster_delete(")
    assert body.index("UPDATE managed_bots SET cluster=NULL") < body.index("DELETE FROM clusters")
    assert "added_by=$1" in body
    assert "404" in body


def test_удаление_предупреждает_о_последствиях() -> None:
    body = _js_fn(MESH, "async function clDelete(")
    assert "askConfirm(" in body
    assert "потеряют эту группу" in body


def test_блок_не_живёт_в_странице_первого_открытия() -> None:
    page = (ROOT / "mini_app" / "index.html").read_text("utf-8")
    assert "clBox" not in page
    assert "nrClusterField" not in page
    assert "window['clLoad']" in _js_fn(SHELL, "function openBotNet(")
