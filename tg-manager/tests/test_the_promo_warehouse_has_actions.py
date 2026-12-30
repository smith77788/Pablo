"""Склад ботов в мини-аппе наконец живой: статусы обновляются, бота можно убрать.

Два дефекта одного экрана (замыслы 3 и 8 docs/INTENT.md):

1. Статусы склада никто не обновлял. `warehouse_refresh_statuses` зовёт
   только бот, и бот, отстоявший свой 21 день, в мини-аппе всё равно
   числился «⏳ Созревает» — экран показывал неправду, пока владелец не
   зайдёт в бота.
2. У строки склада не было ни одного действия: удаление жило только в боте.
"""
from __future__ import annotations

from pathlib import Path

from tests.miniapp_source import api_routes
from tests.miniapp_source import miniapp_html

ROOT = Path(__file__).resolve().parents[1]
WH = (ROOT / "database" / "repos" / "warehouse.py").read_text("utf-8")
DB = (ROOT / "database" / "db.py").read_text("utf-8")
ST = (ROOT / "services" / "mini_app_stars.py").read_text("utf-8")
JS = (ROOT / "mini_app" / "screens" / "app_complaints_audience.js").read_text("utf-8")


def _fn(src: str, name: str) -> str:
    i = src.index(name)
    indent = len(src[:i].rsplit("\n", 1)[-1])
    lines = src[i:].splitlines()
    head = 0
    for n, line in enumerate(lines):
        if line.rstrip().endswith(":") and (
                n == 0 or len(line) - len(line.lstrip()) == indent):
            head = n
            break
    out = []
    for line in lines[head + 1:]:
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


def test_у_обновления_статусов_появился_срез_по_владельцу() -> None:
    """Запрос живёт в database/repos, а не в монолите db.py."""
    assert "async def refresh_owner(" in WH
    body = _fn(WH, "async def refresh_owner(")
    assert "WHERE owner_id=$1 AND status='aging' AND ready_at <= NOW()" in body
    assert "warehouse_refresh_owner" not in DB


def test_экран_обновляет_статусы_до_чтения() -> None:
    body = _fn(ST, "async def promo_overview(")
    i_refresh = body.index("_wh.refresh_owner(pool, uid)")
    i_read = body.index("FROM bot_warehouse WHERE owner_id=$1")
    assert i_refresh < i_read


def test_чужой_склад_обновление_не_трогает() -> None:
    body = _fn(ST, "async def promo_overview(")
    assert "warehouse_refresh_statuses" not in body


def test_созревшие_названы_числом_а_не_молчанием() -> None:
    body = _fn(ST, "async def promo_overview(")
    assert '"matured": int(matured or 0)' in body
    assert "PROMO_DATA.matured" in miniapp_html()


def test_сбой_обновления_не_роняет_экран() -> None:
    body = _fn(ST, "async def promo_overview(")
    assert "статусы склада не обновлены" in body


def test_удаление_со_склада_зарегистрировано() -> None:
    assert "/api/miniapp/promo/warehouse/bot/{bot_id}" in api_routes()


def test_удаляется_только_свой_бот() -> None:
    body = _fn(ST, "async def promo_delete_warehouse_bot(")
    assert "DELETE FROM bot_warehouse WHERE id=$1 AND owner_id=$2 RETURNING id" in body
    assert "Бот на складе не найден" in body
    assert "404" in body


def test_занятого_заказом_бота_не_удалить() -> None:
    body = _fn(ST, "async def promo_delete_warehouse_bot(")
    assert "FROM promo_orders WHERE owner_id=$1 AND bot_id=$2" in body
    assert "409" in body
    assert "незакрытый заказ" in body


def test_проверка_заказа_идёт_до_удаления() -> None:
    body = _fn(ST, "async def promo_delete_warehouse_bot(")
    assert body.index("FROM promo_orders") < body.index("DELETE FROM bot_warehouse")


def test_без_владельца_ручка_молчит() -> None:
    assert "Unauthorized" in _fn(ST, "async def promo_delete_warehouse_bot(")


def test_кнопка_есть_в_строке_склада() -> None:
    assert "promoBotBtns(b)" in miniapp_html()
    assert "deletePromoBot(" in _js_fn("function promoBotBtns(")


def test_удаление_спрашивает_и_объясняет_что_бот_останется() -> None:
    body = _js_fn("async function deletePromoBot(")
    assert "askConfirm(" in body
    assert "Сам бот в Telegram останется" in body
