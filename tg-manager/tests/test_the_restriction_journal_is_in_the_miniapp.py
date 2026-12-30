"""Журнал ограничений виден в мини-аппе, а не только в боте.

Журнал банов, флудвейтов и ограничений ведётся ради одного — разобрать, что
привело к бану. Жил он только в боте («🔔 Алерты» ботоматери). В мини-аппе —
ГЛАВНОМ интерфейсе (docs/INTENT.md, замысел 3) — от него были только числа:
десять записей за сутки в сводке главного экрана и счётчик «ограничений за
неделю» в карточке аккаунта. Истории целиком, среза по важности и свода по
аккаунтам не было нигде (замыслы 6, 7, 8).

Удаления истории здесь нет намеренно: оно необратимо.
"""
from __future__ import annotations

from pathlib import Path

from tests.miniapp_source import api_routes
from tests.miniapp_source import api_source

ROOT = Path(__file__).resolve().parents[1]
SRC = (ROOT / "services" / "mini_app_restrictions.py").read_text("utf-8")
JS = (ROOT / "mini_app" / "screens" / "shield_check.js").read_text("utf-8")


def _fn(name: str) -> str:
    i = SRC.index(name)
    start = SRC.index("\n", i) + 1
    indent = len(SRC[:i].rsplit("\n", 1)[-1])
    out = []
    for line in SRC[start:].splitlines():
        if line.strip() and len(line) - len(line.lstrip()) <= indent:
            break
        out.append(line)
    return "\n".join(out)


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


def test_маршруты_журнала_зарегистрированы() -> None:
    routes = api_routes()
    assert "/api/miniapp/restrictions/journal" in routes
    assert "/api/miniapp/restrictions/journal/summary" in routes


def test_модуль_подключён_к_приложению() -> None:
    api = api_source()
    assert "from services import mini_app_restrictions" in api
    assert "mini_app_restrictions.setup_routes(app, pool)" in api


def test_журнал_только_владельца() -> None:
    body = _fn("async def journal(")
    assert "WHERE re.owner_id=$1" in body
    assert "Unauthorized" in body


def test_имена_подставляются_тоже_по_владельцу() -> None:
    body = _fn("async def journal(")
    assert "a.owner_id = re.owner_id" in body
    assert "b.added_by = re.owner_id" in body


def test_чужой_аккаунт_не_даёт_даже_пустого_среза() -> None:
    body = _fn("async def journal(")
    assert "FROM tg_accounts WHERE id=$1 AND owner_id=$2" in body
    assert "Аккаунт не найден" in body
    assert "404" in body


def test_неизвестная_важность_отклоняется() -> None:
    body = _fn("async def journal(")
    assert "Неизвестная важность события" in body
    assert "400" in body


def test_журнал_ничего_не_удаляет() -> None:
    """Удаление истории ограничений необратимо — такой ручки здесь нет."""
    assert "DELETE" not in SRC.upper().replace("DELETED_AT", "")


def test_вид_события_переводится_а_неизвестный_не_выдумывается() -> None:
    assert 'EVENT_RU.get(ev.lower(), ev or "событие")' in SRC
    assert "flood_wait" in SRC and "Флудвейт" in SRC


def test_сводка_считает_сутки_неделю_и_худших() -> None:
    body = _fn("async def journal_summary(")
    assert "INTERVAL '24 hours'" in body
    assert "INTERVAL '7 days'" in body
    assert "worst_accounts" in body


def test_экран_защиты_грузит_журнал() -> None:
    assert "rjBox" in JS
    assert "window['rjLoad']" in JS
    body = _js_fn("async function rjLoad(")
    assert "/api/miniapp/restrictions/journal" in body
    assert "journal/summary" in body


def test_срез_по_важности_работает_с_экрана() -> None:
    body = _js_fn("function rjSev(")
    assert "window._RJ.sev" in body
    assert "rjLoad()" in body


def test_пусто_и_сбой_выглядят_по_разному() -> None:
    load = _js_fn("async function rjLoad(")
    assert "errHtml(" in load
    render = _js_fn("function rjRender(")
    assert "Записей нет" in render
    assert "Таких записей нет." in render
