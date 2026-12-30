"""План из мини-аппа открывает инструмент, которым задача решается руками.

`plan["navigate_to"]` называет инструмент. В боте по этому ключу рисуется
кнопка (_NAVIGATE_LABELS), а в мини-аппе — ГЛАВНОМ интерфейсе — плана было
некуда открыть: шаги названы, двери нет (docs/INTENT.md, замыслы 3 и 8).

Здесь же стоит сторож: каждая открывашка из MINIAPP_TOOLS обязана
существовать в коде мини-аппа. Иначе первая же переименованная функция даёт
мёртвую кнопку, а «нет мёртвых кнопок» — это замысел 8.
"""
from __future__ import annotations

import re
from pathlib import Path

from services import intent_planner as ip
from tests.miniapp_source import miniapp_source
from tests.miniapp_source import api_function

ROOT = Path(__file__).resolve().parents[1]
JS = (ROOT / "mini_app" / "screens" / "growth_plan.js").read_text("utf-8")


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


def test_каждая_открывашка_существует_в_мини_аппе() -> None:
    ui = miniapp_source()
    missing = [fn for fn, _ in ip.MINIAPP_TOOLS.values()
               if not re.search(rf"function\s+{re.escape(fn)}\s*\(", ui)]
    assert not missing, f"кнопка ведёт в никуда: {missing}"


def test_открывашку_можно_звать_без_аргументов() -> None:
    """Кнопка вызывает функцию как есть: аргумент обязан быть необязательным.

    Либо значение по умолчанию, либо проверка на пустоту в теле. Иначе тап по
    кнопке падает на первом же обращении к несуществующему аргументу.
    """
    ui = miniapp_source()
    bad = []
    for fn, _ in ip.MINIAPP_TOOLS.values():
        m = re.search(rf"function\s+{re.escape(fn)}\s*\(([^)]*)\)\s*\{{", ui)
        assert m, f"открывашка {fn} не найдена"
        args = [a.strip() for a in m.group(1).split(",") if a.strip()]
        body = ui[m.end():m.end() + 1500]
        for arg in args:
            if "=" in arg:
                continue
            name = re.escape(arg)
            guarded = re.search(
                rf"(if\s*\(\s*!?{name}\b|{name}\s*&&|{name}\s*\?|{name}\s*===|"
                rf"{name}\s*!==|{name}\s*\|\|)", body)
            if not guarded:
                bad.append((fn, arg))
    assert not bad, (
        f"аргумент открывашки не защищён от пустоты: {bad}")


def test_каждый_ключ_навигации_бота_известен_карте() -> None:
    """Ключ, который умеет бот, но не знает мини-апп, — тихая дыра."""
    src = (ROOT / "bot" / "handlers" / "intent_engine.py").read_text("utf-8")
    block = src[src.index("_NAVIGATE_LABELS"):]
    block = block[:block.index("}")]
    keys = set(re.findall(r'"([a-z_]+)":', block))
    assert keys <= set(ip.MINIAPP_TOOLS), (
        f"бот ведёт туда, куда мини-апп не умеет: {keys - set(ip.MINIAPP_TOOLS)}")


def test_неизвестный_ключ_не_подменяется_главной() -> None:
    assert ip.miniapp_tool({"navigate_to": "неведомое"}) is None
    assert ip.miniapp_tool({}) is None
    # Кнопка, ведущая не туда, хуже отсутствующей.
    assert ip.miniapp_tool({"navigate_to": "factory"})["open"] == "openFactory"


def test_обе_двери_отдают_инструмент() -> None:
    assert "miniapp_tool(plan)" in api_function("intent_plan")
    assert "_tool_for(plan)" in api_function("intent_detail")


def test_экран_не_заводит_своей_копии_списка() -> None:
    for key, (fn, label) in ip.MINIAPP_TOOLS.items():
        assert f"'{key}'" not in JS, f"ключ {key} вшит в экран"
        assert label not in JS, f"подпись «{label}» скопирована в экран"


def test_пустой_инструмент_не_рисует_кнопку() -> None:
    body = _js_fn("function _ihToolHtml(")
    assert "!tool.open" in body, "кнопка нарисуется без адреса"


def test_незагруженный_раздел_говорит_словами() -> None:
    body = _js_fn("function openIntentTool(")
    assert "typeof fn !== 'function'" in body
    assert "ещё не загрузился" in body, "тап молча ничего не делает"
