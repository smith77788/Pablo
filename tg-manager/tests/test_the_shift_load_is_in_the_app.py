"""Нагрузка смены видна в мини-аппе, и «без перерыва» названо честно.

НАХОДКА. Изобретение №24 («счётчик нагрузки смены»: сколько диалогов у
каждого, сколько из них тяжёлых, сколько человек работает без перерыва)
работало только в команде бота `/shift`. В мини-аппе раздел «Команда»
показывал состав и кто на смене, но не нагрузку — выгорание и ошибки,
которые видно заранее, оставались не видны.

Что стережётся здесь:
  * «без перерыва» считается ПО АКТИВНОСТИ в диалогах, и экран так и пишет:
    табеля и трекера рабочего времени у продукта нет, выдавать одно за
    другое нельзя;
  * подсказка «разгрузить» появляется только при настоящем перекосе (вдвое
    больше, чем в среднем у ОСТАЛЬНЫХ) — иначе это шум;
  * ручка только читает: ничего не переназначает.

Замыслы 3, 6 и 8 docs/INTENT.md.
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
API = (ROOT / "services" / "mini_app_sales_home.py").read_text("utf-8")
JS = (ROOT / "mini_app" / "screens" / "sales_manager.js").read_text("utf-8")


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


def _api_block() -> str:
    return API.split("async def shift(request)")[1].split("\n    async def")[0]


def test_ручка_появилась_и_подключена() -> None:
    assert '"/api/miniapp/sales/shift"' in API
    assert "api('/api/miniapp/sales/shift')" in JS


def test_нагрузку_считает_свой_сервис_а_не_ручка() -> None:
    body = _api_block()
    assert "_sl.rows(pool, uid)" in body
    assert "_sl.overloaded(rows)" in body
    assert "SELECT" not in body, "второго счёта нагрузки быть не должно"


def test_ручка_ничего_не_меняет() -> None:
    body = _api_block()
    for forbidden in ("INSERT", "UPDATE", "DELETE", "pool.execute"):
        assert forbidden not in body


def test_окно_и_перерыв_названы_числами() -> None:
    body = _api_block()
    assert '"window_hours": int(_sl.WINDOW_H)' in body
    assert '"break_minutes": int(_sl.BREAK_MIN)' in body
    js = _js_fn("function spShiftHtml(")
    assert "data.window_hours" in js and "data.break_minutes" in js


def test_экран_говорит_откуда_взято_без_перерыва() -> None:
    js = _js_fn("function spShiftHtml(")
    assert "по активности в диалогах" in js


def test_подсказка_разгрузить_только_при_перекосе() -> None:
    from services import shift_load as sl

    ровно = [{"user_id": 1, "dialogs": 10}, {"user_id": 2, "dialogs": 9}]
    assert sl.overloaded(ровно) == [], "без перекоса подсказки быть не должно"
    перекос = [{"user_id": 1, "dialogs": 40}, {"user_id": 2, "dialogs": 5},
               {"user_id": 3, "dialogs": 4}]
    assert sl.overloaded(перекос) == [1]


def test_один_человек_в_смене_перекосом_не_считается() -> None:
    from services import shift_load as sl

    assert sl.overloaded([{"user_id": 1, "dialogs": 99}]) == []


def test_перекос_виден_на_экране_словами() -> None:
    js = _js_fn("function spShiftHtml(")
    assert "p.overloaded" in js
    assert "стоит разгрузить" in js


def test_сбой_нагрузки_не_прячет_состав_команды() -> None:
    assert "api('/api/miniapp/sales/shift').catch(() => null)" in JS
    js = _js_fn("function spShiftHtml(")
    assert "data === null" in js and "не прочиталась" in js


def test_пустая_смена_не_рисует_пустой_раздел() -> None:
    js = _js_fn("function spShiftHtml(")
    assert "if (!rows.length) return ''" in js
