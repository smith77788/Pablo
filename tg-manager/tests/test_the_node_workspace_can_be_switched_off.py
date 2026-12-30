"""Рабочее пространство узла можно выключить, а не только стереть.

У ноды в мини-аппе была ровно одна кнопка — 🗑, удаляющая запись насовсем.
Обратимое выключение (`nodes_engine.deactivate_workspace`, флаг is_active)
умел только бот, хотя экран этот флаг уже РИСУЕТ кружком 🟢/⚫ и считает по
нему «активных». Замыслы 3, 8 и 10 docs/INTENT.md.

Попутный дефект: `node_delete` отвечал {"ok": true} на чужой и на
несуществующий узел — экран сообщал об удалении того, чего не удалял.
"""
from __future__ import annotations

from pathlib import Path

from tests.miniapp_source import api_function
from tests.miniapp_source import api_routes
from tests.miniapp_source import miniapp_html

ROOT = Path(__file__).resolve().parents[1]
JS = (ROOT / "mini_app" / "screens" / "app_content_graph.js").read_text("utf-8")


def _js_fn(name: str) -> str:
    i = JS.index(name)
    start = JS.index("{", i)
    depth = 0
    for j in range(start, len(JS)):
        if JS[j] == "{":
            depth += 1
        elif JS[j] == "}":
            depth -= 1
            if depth == 0:
                return JS[i:j + 1]
    raise AssertionError(f"не нашёл конец функции {name}")


def test_ручка_включения_зарегистрирована() -> None:
    assert "/api/miniapp/node/{node_id}/active" in api_routes()


def test_выключение_идёт_через_общий_код_подсистемы() -> None:
    body = api_function("node_active")
    assert "deactivate_workspace(pool, node_id, uid)" in body


def test_включение_обратимо_и_по_владельцу() -> None:
    body = api_function("node_active")
    assert "SET is_active=TRUE" in body
    assert "WHERE id=$1 AND owner_id=$2 RETURNING id" in body


def test_чужой_узел_не_переключить() -> None:
    body = api_function("node_active")
    assert "Узел не найден" in body
    assert "404" in body


def test_состояние_перечитывается_из_базы() -> None:
    body = api_function("node_active")
    assert "SELECT is_active FROM bm_telegram_nodes" in body
    assert "База не подтвердила новое состояние узла" in body
    assert "503" in body


def test_без_владельца_ручка_молчит() -> None:
    assert "Unauthorized" in api_function("node_active")


def test_удаление_больше_не_врёт_об_успехе() -> None:
    body = api_function("node_delete")
    assert "RETURNING id" in body
    assert "gone is None" in body
    assert "Узел не найден" in body


def test_удаление_не_подтверждается_пустым_execute() -> None:
    body = api_function("node_delete")
    assert "await pool.execute(\n" not in body


def test_кнопка_есть_в_строке_узла() -> None:
    page = miniapp_html()
    assert "nodeActBtn(n)" in page
    body = _js_fn("function nodeActBtn(")
    assert "nodeActSet(" in body
    assert "Выключить узел" in body
    assert "Включить узел" in body


def test_выключение_спрашивает_и_обещает_обратимость() -> None:
    body = _js_fn("async function nodeActSet(")
    assert "askConfirm(" in body
    assert "это не удаление" in body


def test_включение_не_спрашивает_лишнего() -> None:
    body = _js_fn("async function nodeActSet(")
    assert "if (!active && !await askConfirm(" in body


def test_экран_перечитывает_список_после_переключения() -> None:
    body = _js_fn("async function nodeActSet(")
    assert "openNodes()" in body
    assert "r.message" in body
