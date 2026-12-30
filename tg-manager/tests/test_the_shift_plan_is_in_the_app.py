"""Смена по прогнозу видна в мини-аппе и не выдаёт прогноз за обещание.

НАХОДКА. Изобретение №34 («смена по прогнозу») считалось только для команды
бота `/plan`. В мини-аппе, где владелец и зовёт людей в команду, расписания
не было вовсе: смены ставили «как привыкли», и в чужие часы сидели лишние
люди, а в свои не было никого.

Что стережётся здесь:
  * предел человека ИЗМЕРЕН (максимум диалогов за час у этого же бизнеса), а
    не взят нормой из воздуха; нечего измерять — расписания нет и сказано
    почему;
  * нехватка людей говорится прямо, а не прячется делением поровну;
  * час, где клиентов почти не бывает, в смену не ставится;
  * отрезки смены склеивает сервис, а не экран: иначе бот и мини-апп
    предложили бы разные смены;
  * расписание ничего не назначает само.

Замыслы 3, 6 и 9 docs/INTENT.md.
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
API = (ROOT / "services" / "mini_app_sales_home.py").read_text("utf-8")
JS = (ROOT / "mini_app" / "screens" / "sales_manager.js").read_text("utf-8")


def _api_block() -> str:
    return API.split("async def shift_plan(request)")[1].split(
        "\n    app.router")[0]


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


def test_ручка_есть_и_экран_её_зовёт() -> None:
    assert '"/api/miniapp/sales/shift_plan"' in API
    assert "api('/api/miniapp/sales/shift_plan')" in JS


def test_расписание_считает_сервис() -> None:
    body = _api_block()
    assert "_sp.report(pool, uid)" in body
    assert "_sp.runs(rows)" in body
    assert "_sp.span_text(run)" in body
    assert "SELECT" not in body


def test_ручка_ничего_не_назначает() -> None:
    body = _api_block()
    for forbidden in ("INSERT", "UPDATE", "DELETE", "set_shift", "pool.execute"):
        assert forbidden not in body


def test_предел_измеренный_а_не_норма() -> None:
    body = _api_block()
    assert "Норму из воздуха не возьму" in body
    js = _js_fn("function spShiftPlanHtml(")
    assert "измеренный предел, не норма из воздуха" in js


def test_нет_измерения_нет_расписания_и_сказано_почему() -> None:
    from services import shift_plan as sp

    assert sp.plan({(0, 9): 10.0}, None, 3) == []
    body = _api_block()
    assert "Пока не из чего считать" in body
    js = _js_fn("function spShiftPlanHtml(")
    assert "data.reason" in js


def test_нехватка_людей_названа_прямо() -> None:
    from services import shift_plan as sp

    rows = sp.plan({(0, 9): 12.0}, 2.0, 1)
    assert rows and rows[0]["short"] >= 1
    js = _js_fn("function spShiftPlanHtml(")
    assert "не хватает" in js
    assert "Людей поровну я не делю" in js


def test_пустой_час_в_смену_не_ставится() -> None:
    from services import shift_plan as sp

    assert sp.plan({(0, 3): 0.2}, 5.0, 2) == [], \
        "держать человека там, где клиентов нет, не за что"


def test_соседние_часы_склеивает_сервис() -> None:
    from services import shift_plan as sp

    rows = sp.plan({(0, 9): 4.0, (0, 10): 4.0, (0, 14): 4.0}, 4.0, 2)
    spans = [sp.span_text(r) for r in sp.runs(rows)]
    assert spans == ["09:00–11:00", "14:00"]


def test_прогноз_назван_прогнозом() -> None:
    body = _api_block()
    assert "а не обещание" in body
    js = _js_fn("function spShiftPlanHtml(")
    assert "data.note" in js


def test_сбой_расписания_не_прячет_состав_команды() -> None:
    assert "api('/api/miniapp/sales/shift_plan').catch(() => null)" in JS
    js = _js_fn("function spShiftPlanHtml(")
    assert "data === null" in js
