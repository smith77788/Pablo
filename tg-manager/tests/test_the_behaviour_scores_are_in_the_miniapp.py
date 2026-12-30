"""Поведенческая аналитика видна в мини-аппе, а не только в боте.

Баллы внимания, привычки и экосистемы, аномалии и память поиска считает
`services/behavioral_engine`, а показывал их только бот. В мини-аппе —
ГЛАВНОМ интерфейсе (docs/INTENT.md, замысел 3) — подсчёт шёл, но владельцу
был невидим: живого центра управления тем, что уже есть, не получалось
(замыслы 6 и 8).

Сторожа: балл берётся только из белого списка, имена сущностей читаются
ТОЛЬКО из хозяйства владельца, а пустой список назван вслух.
"""
from __future__ import annotations

from pathlib import Path

from tests.miniapp_source import api_routes
from tests.miniapp_source import api_source

ROOT = Path(__file__).resolve().parents[1]
SRC = (ROOT / "services" / "mini_app_behavior.py").read_text("utf-8")
ENG = (ROOT / "services" / "behavioral_engine.py").read_text("utf-8")
JS = (ROOT / "mini_app" / "screens" / "app_operations.js").read_text("utf-8")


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


def test_все_ручки_зарегистрированы() -> None:
    routes = api_routes()
    for path in ("/api/miniapp/behavior",
                 "/api/miniapp/behavior/anomalies",
                 "/api/miniapp/behavior/keywords"):
        assert path in routes, path


def test_модуль_подключён_к_приложению() -> None:
    api = api_source()
    assert "mini_app_behavior.setup_routes(app, pool)" in api
    assert "from services import mini_app_behavior" in api


def test_балл_только_из_белого_списка() -> None:
    body = _fn(SRC, "async def behavior(")
    assert "key not in SCORES" in body
    assert "400" in body
    assert "SCORES[key]" in body
    # Белый список — это сами поля таблицы, и других в SQL не попадёт.
    assert '"attention": "attention_score"' in SRC
    assert '"habit": "habit_score"' in SRC
    assert '"ecosystem": "ecosystem_score"' in SRC


def test_три_балла_названы_по_русски() -> None:
    assert '"attention": "Внимание"' in SRC
    assert '"habit": "Привычка"' in SRC
    assert '"ecosystem": "Экосистема"' in SRC


def test_имена_сущностей_только_из_хозяйства_владельца() -> None:
    body = _fn(ENG, "async def label_entities(")
    assert "added_by=$1" in body, "боты — только свои"
    assert body.count("owner_id=$1") >= 3, "каналы, ключи и аккаунты — только свои"
    assert "int(owner_id), ids" in body


def test_неизвестное_имя_не_выдумывается() -> None:
    body = _fn(SRC, "async def behavior(")
    assert 'names.get((kind, ent_id), "")' in body
    js = _js_fn("function bhRender(")
    assert "r.entity_type_ru + ' ' + r.entity_id" in js


def test_аномалии_читают_только_свои_события() -> None:
    body = _fn(SRC, "async def anomalies(")
    assert "WHERE owner_id=$1 AND event_type='anomaly'" in body


def test_без_владельца_ручки_молчат() -> None:
    for name in ("async def behavior(", "async def anomalies(",
                 "async def keywords("):
        assert "Unauthorized" in _fn(SRC, name), name


def test_экран_читает_все_три_среза() -> None:
    opener = _js_fn("function openAnalytics(")
    for fn in ("bhLoad", "bhAnomalies", "bhKeywords"):
        assert "window['" + fn + "']" in opener, fn


def test_экран_переключает_балл() -> None:
    body = _js_fn("function bhRender(")
    assert "bhLoad(" in body
    assert "d.scores" in body


def test_пустота_названа_вслух() -> None:
    assert "Баллов ещё нет" in _js_fn("function bhRender(")
    assert "Аномалий нет" in _js_fn("async function bhAnomalies(")
    assert "Поиском ещё не пользовались" in _js_fn("async function bhKeywords(")


def test_блок_не_живёт_в_странице_первого_открытия() -> None:
    page = (ROOT / "mini_app" / "index.html").read_text("utf-8")
    assert "bhBox" not in page
    assert "bhMount()" in _js_fn("async function bhLoad(")
