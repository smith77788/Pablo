"""Прайс по фото полки работает в мини-аппе и ничего не выдумывает.

НАХОДКА. Изобретение №11 («каталог по фото полки») жило только в боте: фото
в чат, цены голосом. Владелец, который заводит точку в мини-аппе, упирался в
ручной ввод прайса — работа на вечер, на которой запуск и бросают.

Что стережётся здесь:
  * модель называет ТОЛЬКО предметы: цены берутся от человека;
  * позиции заводятся выключенными и с нулевой ценой — такой товар клиентам
    не показывается;
  * включаются только позиции с полки, ждущие цену;
  * чужая персона не отличается от «нет»: 404;
  * фото с ограничением по размеру и русским отказом;
  * «готово» без единой включённой позиции не пишется.

Замыслы 3, 4 и 8 docs/INTENT.md.
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
API = (ROOT / "services" / "mini_app_shelf.py").read_text("utf-8")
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
    return API.split(f"async def {name}(request")[1].split("\n    async def")[0]


def test_маршруты_есть_и_подключены() -> None:
    for route in ("/api/miniapp/sales/shelf/{persona_id}",
                  "/api/miniapp/sales/shelf/{persona_id}/photo",
                  "/api/miniapp/sales/shelf/{persona_id}/prices"):
        assert f'"{route}"' in API
    assert "mini_app_shelf.setup_routes(app, pool)" in WIRE


def test_разбор_и_запись_делает_сервис() -> None:
    assert "from services import shelf_catalog as _shelf" in API
    for call in ("_shelf.read_shelf(", "_shelf.add_drafts(",
                 "_shelf.waiting(", "_shelf.apply_prices("):
        assert call in API
    assert "INSERT INTO bot_sales_products" not in API


def test_чужая_персона_это_404() -> None:
    assert 'int(row["owner_id"]) != int(uid)' in API
    assert API.count('_err("Менеджер не найден", 404)') >= 3


def test_фото_ограничено_и_отказ_по_русски() -> None:
    assert "MAX_PHOTO_BYTES = 8 * 1024 * 1024" in API
    assert "Фото больше 8 МБ" in API
    assert "Фото не приложено." in API
    js = _js_fn("async function spShelfSend(")
    assert "8 * 1024 * 1024" in js, "экран не должен грузить заведомо лишнее"


def test_цены_берутся_от_человека_а_не_от_модели() -> None:
    body = _api_fn("shelf_prices")
    assert '"price_cents"' in body
    assert "cents > 0" in body
    assert "Назовите цену хотя бы одной позиции." in body


def test_пустой_результат_назван_причиной_а_не_тишиной() -> None:
    body = _api_fn("shelf_photo")
    assert "Снимите полку" in body
    js = _js_fn("function spShelfHtml(")
    assert "reason" in js


def test_ни_одна_позиция_не_включилась_это_не_готово() -> None:
    body = _api_fn("shelf_prices")
    assert "Ни одна позиция не включилась" in body and "409" in body


def test_позиции_заводятся_выключенными() -> None:
    src = (ROOT / "services" / "shelf_catalog.py").read_text("utf-8")
    add = src.split("async def add_drafts")[1].split("\nasync def ")[0]
    sql = " ".join(add.split())
    assert "price_cents, in_stock, is_active" in sql
    assert "VALUES($1,$2,$3,0,TRUE,FALSE" in sql, \
        "товар с полки обязан заводиться без цены и выключенным"


def test_включаются_только_позиции_с_полки() -> None:
    src = (ROOT / "services" / "shelf_catalog.py").read_text("utf-8")
    apply_ = src.split("async def apply_prices")[1].split("\ndef ")[0]
    assert "attributes->>'shelf' = 'true'" in apply_
    assert "AND NOT is_active" in apply_


def test_экран_объясняет_границу_до_нажатия() -> None:
    js = _js_fn("function spShelfHtml(")
    assert "цены он " in js and "не выдумывает" in js
    assert "товар без цены клиентам не показывается" in js


def test_включение_спрашивает_подтверждение() -> None:
    js = _js_fn("async function _spShelfPrices(")
    assert "askConfirm(" in js
    assert "станут видны клиентам" in js


def test_кнопка_есть_на_экране_менеджера() -> None:
    assert 'onclick="spShelf()"' in JS
    assert "api('/api/miniapp/sales/shelf/' + pid)" in JS
