"""Торговый квартал (№50) живёт в мини-аппе, и покупателя никто не передаёт.

НАХОДКА. Квартал соседей-продавцов был только командой бота `/quarter`:
вступление, выход и поиск соседа с товаром набирались текстом. Владелец,
который ведёт продажи в мини-аппе, не видел ни своего квартала, ни числа
витрин в нём, и, когда товара не было, терял покупателя молча.

Что стережётся здесь:
  * правила квартала считает `services/trade_quarter` — второго расчёта нет;
  * передача покупателя — это ТЕКСТ со ссылкой, который владелец отправляет
    сам: ни одна ручка никому ничего не шлёт;
  * вступление и выход перечитываются: «вступили» без записи писать нельзя;
  * поиск ничего не пишет;
  * пустой квартал не выдаётся за сеть.

Замыслы 3, 8 и 9 docs/INTENT.md.
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
API = (ROOT / "services" / "mini_app_quarter.py").read_text("utf-8")
WIRE = (ROOT / "services" / "mini_app_sales.py").read_text("utf-8")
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


def _api_fn(name: str) -> str:
    head = f"async def {name}(request"
    return API.split(head)[1].split("\n    async def")[0]


def test_маршруты_есть_и_подключены() -> None:
    for route in ("/api/miniapp/sales/quarter",
                  "/api/miniapp/sales/quarter/join",
                  "/api/miniapp/sales/quarter/leave",
                  "/api/miniapp/sales/quarter/search"):
        assert f'"{route}"' in API
    assert "mini_app_quarter.setup_routes(app, pool)" in WIRE


def test_правила_квартала_считает_сервис() -> None:
    assert "from services import trade_quarter as _tq" in API
    for call in ("_tq.quarter_of(", "_tq.members(", "_tq.neighbours_with(",
                 "_tq.valid_name(", "_tq.hand_over_text("):
        assert call in API
    assert "SELECT" not in API, "второго расчёта квартала быть не должно"


def test_никому_ничего_не_отправляется() -> None:
    for forbidden in ("send_message", "bot.", "aiogram"):
        assert forbidden not in API


def test_поиск_соседа_ничего_не_пишет() -> None:
    body = _api_fn("quarter_search")
    for forbidden in ("INSERT", "UPDATE", "DELETE", "set_platform_setting"):
        assert forbidden not in body


def test_вступление_перечитывается() -> None:
    body = _api_fn("quarter_join")
    assert "_tq.quarter_of(pool, uid)" in body
    assert "не сохранилось" in body and "503" in body


def test_выход_перечитывается_и_не_врёт_на_пустом() -> None:
    body = _api_fn("quarter_leave")
    assert "и так ни в каком квартале" in body and "409" in body
    assert "не сохранился" in body


def test_поиск_без_квартала_отказывает_словами() -> None:
    body = _api_fn("quarter_search")
    assert "Сначала вступите в квартал." in body
    assert "Напишите, какого товара нет." in body


def test_название_квартала_проверяется_до_записи() -> None:
    from services import trade_quarter as tq

    assert tq.valid_name("Левый берег, шины") == "Левый берег, шины"
    assert tq.valid_name("   ") == ""
    assert tq.valid_name("<script>") == ""
    body = _api_fn("quarter_join")
    assert "_tq.valid_name(said)" in body


def test_себя_соседом_не_предлагаем() -> None:
    assert "without=uid" in API


def test_экран_говорит_что_передача_это_текст() -> None:
    assert "'/api/miniapp/sales/quarter'" in JS
    assert "spQuarter()" in JS, "кнопка в инструментах продаж"
    body = _js_fn("async function spQuarter(")
    assert "quarter/join" in body and "quarter/leave" in body
    assert "quarter/search" in body
    assert "Передача — это текст" in API


def test_пустой_квартал_не_выдаётся_за_сеть() -> None:
    offers = _js_fn("function spQuarterOffersHtml(")
    assert "Соседа с этим товаром нет" in offers
    assert "в наличии и с ценой" in offers


def test_текст_для_покупателя_не_подставляется_в_разметку() -> None:
    offers = _js_fn("function spQuarterOffersHtml(")
    assert "window._spQuarterTexts" in offers
    rows = offers.split("offers.map((o, i) =>")[1]
    assert "o.hand_over" not in rows, "в onclick чужой текст подставлять нельзя"
    assert "UI.button('Скопировать', 'spQuarterCopy', i)" in rows
    copy = _js_fn("function spQuarterCopy(")
    assert "copyText(txt)" in copy


def test_выход_спрашивает_подтверждение() -> None:
    body = _js_fn("async function spQuarter(")
    assert "askConfirm(" in body
