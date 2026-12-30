"""Итог дня продавца виден в мини-аппе, и выключатель стал двусторонним.

Вечерний итог (заказы и деньги за сутки, кто ждёт подтверждения, что
спрашивали, а в прайсе нет) жил только в боте: одно сообщение в 20–23 по
Москве. В мини-аппе — ГЛАВНОМ интерфейсе (docs/INTENT.md, замысел 3) — его
не было совсем.

Главный дефект: выключатель был ОДНОСТОРОННИМ. `sales_evening.mute` ставил
muted=TRUE, а снять флаг было нечем ни в боте, ни в мини-аппе — нажавший «не
присылать» терял сводку навсегда (замысел 8).
"""
from __future__ import annotations

from pathlib import Path

from tests.miniapp_source import api_routes
from tests.miniapp_source import api_source

ROOT = Path(__file__).resolve().parents[1]
SRC = (ROOT / "services" / "mini_app_evening.py").read_text("utf-8")
SE = (ROOT / "services" / "sales_evening.py").read_text("utf-8")
JS = (ROOT / "mini_app" / "screens" / "sales_growth.js").read_text("utf-8")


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


def test_маршруты_итога_зарегистрированы() -> None:
    routes = api_routes()
    assert "/api/miniapp/evening" in routes
    assert "/api/miniapp/evening/mute" in routes


def test_модуль_подключён_к_приложению() -> None:
    api = api_source()
    assert "from services import mini_app_evening" in api
    assert "mini_app_evening.setup_routes(app, pool)" in api


def test_у_подсистемы_появился_обратный_выключатель() -> None:
    assert "async def unmute(" in SE
    assert "DO UPDATE SET muted=FALSE" in SE


def test_ручка_умеет_и_включать_и_выключать() -> None:
    body = _fn(SRC, "async def evening_mute(")
    assert "await _se.mute(pool, uid)" in body
    assert "await _se.unmute(pool, uid)" in body
    assert 'body.get("muted", True)' in body


def test_состояние_перечитывается_из_базы() -> None:
    body = _fn(SRC, "async def evening_mute(")
    assert "_se.state(pool, uid)" in body
    assert "База не подтвердила новое состояние итога дня" in body
    assert "503" in body


def test_цифры_берутся_из_самой_подсистемы_а_не_переписываются() -> None:
    body = _fn(SRC, "async def evening(")
    assert "_se.read(pool, uid)" in body


def test_суммы_идут_по_валютам() -> None:
    body = _fn(SRC, "async def evening(")
    assert '"currency": cur' in body
    # Ни одной общей суммы денег: складывать валюты нельзя.
    assert "sum(s[\"cents\"]" not in body


def test_пустой_день_назван_пустым_а_не_поломкой() -> None:
    body = _fn(SRC, "async def evening(")
    assert '"empty"' in body
    assert "За сутки считать нечего" in JS


def test_без_владельца_ручки_молчат() -> None:
    assert "Unauthorized" in _fn(SRC, "async def evening(")
    assert "Unauthorized" in _fn(SRC, "async def evening_mute(")


def test_экран_продаж_грузит_итог() -> None:
    assert "window['evLoad']" in JS
    body = _js_fn("async function evLoad(")
    assert "/api/miniapp/evening" in body


def test_на_экране_есть_обе_кнопки() -> None:
    body = _js_fn("function evRender(")
    assert "Присылать снова" in body
    assert "Не присылать итог" in body


def test_экран_не_складывает_валюты() -> None:
    body = _js_fn("function evRender(")
    assert "(d.sums || []).map" in body
    assert "s.currency" in body
