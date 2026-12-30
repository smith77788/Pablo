"""Закупка под прогноз видна в мини-аппе целиком, а не тройкой раз в неделю.

НАХОДКА. Прогноз («осталось 4 шт., хватит дней на 6, докупить ~20») жил ОДНОЙ
строкой в недельной сводке и называл не больше ТРЁХ товаров. Закупаются не по
тройке: четвёртый товар, который кончится послезавтра, владелец не видел
вовсе, а в мини-аппе прогноза не было совсем.

Что стережётся здесь:
  * обрезка тройкой осталась только у недельной сводки — экран получает всё;
  * остаток CRM сама не уменьшает, и это сказано прямо, а не подразумевается;
  * товар без указанного остатка в прогноз не попадает — сколько таких,
    названо числом, иначе пустой прогноз не отличить от «всё хорошо»;
  * ручка только читает: заказ поставщику оформляет владелец.

Замыслы 3, 7 и 8 docs/INTENT.md.
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
API = (ROOT / "services" / "mini_app_crm_tools.py").read_text("utf-8")
CS = (ROOT / "services" / "crm_stock.py").read_text("utf-8")
JS = (ROOT / "mini_app" / "crm_tools.js").read_text("utf-8")


def _api_block() -> str:
    return API.split("async def stock(request")[1].split("\n    app.router")[0]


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


def test_marshrut_i_dver():
    assert 'app.router.add_get("/api/miniapp/crm/tools/stock", stock)' in API
    snap = (ROOT / "tests" / "miniapp_routes_snapshot.txt").read_text("utf-8")
    assert "GET /api/miniapp/crm/tools/stock" in snap
    assert "'stock', '📦 Что скоро закончится'" in JS
    assert "if (k === 'stock') return stock();" in JS


def test_ekran_poluchaet_ves_prognoz():
    assert "def plan(rows: list[dict], top: Optional[int] = TOP)" in CS
    fn = CS.split("async def report(")[1].split("\nasync def ")[0]
    assert "plan(rows, top=None)" in fn, "экрану — всё, сводке — первые TOP"


def test_nedelnaya_svodka_po_prezhnemu_rezhet_troikoi():
    fn = CS.split("async def weekly_line(")[1]
    assert "plan(rows)" in fn, "сводка должна остаться с обрезкой по умолчанию"
    assert "TOP = 3" in CS


def test_tovary_bez_ostatka_nazvany_chislom():
    fn = CS.split("async def report(")[1].split("\nasync def ")[0]
    assert '"untracked": max(total - tracked, 0)' in fn
    screen = _js_fn("async function stock(")
    assert "d.untracked" in screen
    assert "в прогноз не попадают вовсе" in screen


def test_ostatok_nazvan_svoim_imenem():
    assert "CRM его сама" in _api_block() and "не уменьшает" in _api_block()
    screen = _js_fn("async function stock(")
    assert "esc(d.note" in screen or "esc(d.note || '')" in screen or "text(d.note" in screen


def test_ruchka_tolko_chitaet():
    block = _api_block()
    for bad in ("INSERT", "UPDATE", "DELETE", "send_message"):
        assert bad not in block, f"прогноз ничего не меняет: {bad}"
    assert "Заказ поставщику оформляете вы" in block


def test_pustoi_prognoz_obyasnyaet_pochemu():
    screen = _js_fn("async function stock(")
    assert "Остаток не указан ни у одного товара" in screen
    assert "Ни один товар не кончается" in screen
    assert "d.min_sold" in screen, "порог продаж должен быть назван"
