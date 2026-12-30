"""Магазин продавца виден и управляем из мини-аппа, а не только из бота.

НАХОДКА. Магазин (`/shop`, services/sales_shop.py — витрина из канала,
принимающая заказы) жил ТОЛЬКО в боте. Главный экран продаж знал о нём одно
булево поле `shop` у продавца и не показывал ни ссылки на витрину, ни
состояния канала. Владелец, который ведёт продажи в мини-аппе (замысел 3 —
мини-апп главный интерфейс), не мог ни открыть свою витрину, ни понять,
почему покупателю пишут «канал не подтверждён».

ВТОРАЯ НАХОДКА. Канал подтверждался и новые товары подхватывались ТОЛЬКО
периодическим обходом (`run_sweep`, раз в SYNC_HOURS часов): владелец ставил
ссылку в канал и часами видел предупреждение, не имея способа сказать
«проверь сейчас». Правило проверки при этом одно — `_apply`; новая ручка
зовёт его же через `sales_shop.recheck`, а не пишет второе.

Замыслы 3, 7 и 8 docs/INTENT.md.
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
API = (ROOT / "services" / "mini_app_sales_home.py").read_text("utf-8")
SHOP = (ROOT / "services" / "sales_shop.py").read_text("utf-8")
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


def test_ручки_магазина_появились() -> None:
    assert '"/api/miniapp/sales/shops"' in API
    assert '"/api/miniapp/sales/shop/{persona_id}/recheck"' in API


def test_экран_продаж_их_зовёт() -> None:
    assert "api('/api/miniapp/sales/shops')" in JS
    assert "'/api/miniapp/sales/shop/' + Number(personaId) + '/recheck'" in JS


def test_сбой_списка_магазинов_не_роняет_экран_продаж() -> None:
    """Магазин — не главное на этом экране: его сбой не прячет заказы."""
    assert "api('/api/miniapp/sales/shops').catch(() => null)" in JS
    body = _js_fn("function spShopsHtml(")
    assert "data === null" in body, "сбой обязан отличаться от «магазинов нет»"
    assert "не прочитался" in body


def test_чужой_магазин_не_открывается() -> None:
    body = API.split("async def shop_recheck")[1].split("\n    async def")[0]
    assert 'int(shop.get("owner_id") or 0) != int(uid)' in body
    assert '"Магазин не найден", 404' in body


def test_причина_от_телеграма_доходит_словами() -> None:
    body = API.split("async def shop_recheck")[1].split("\n    async def")[0]
    assert "SourceError" in body and "409" in body, (
        "«канал закрыт» — это не 500, а причина для владельца"
    )


def test_проверка_канала_не_пишет_своего_правила() -> None:
    body = SHOP.split("async def recheck")[1].split("\nasync def")[0]
    assert "_apply(" in body, "правило проверки одно на обход и на кнопку"
    assert "of_persona(" in body, "состояние обязано перечитываться после записи"


def test_магазин_без_канала_честно_отказывает() -> None:
    body = SHOP.split("async def recheck")[1].split("\nasync def")[0]
    assert "не указан канал" in body


def test_состояние_канала_приходит_с_сервера() -> None:
    body = _js_fn("function spShopsHtml(")
    assert "sh.channel_ok" in body
    assert "канал не подтверждён" in body


def test_кнопка_проверки_только_там_где_есть_что_проверять() -> None:
    body = _js_fn("function spShopsHtml(")
    assert "sh.channel && !sh.channel_ok" in body, (
        "у подтверждённого канала и у магазина без канала проверять нечего")


def test_итог_проверки_назван_числами_а_не_словом_готово() -> None:
    body = _js_fn("async function spShopRecheck(")
    assert "r.added" in body and "r.repriced" in body
    assert "Ссылки на магазин в канале пока нет" in body, (
        "неподтверждённый канал — не успех и не ошибка")


def test_витрина_открывается_ссылкой_с_сервера() -> None:
    body = _js_fn("function spShopsHtml(")
    assert "sh.link" in body and 'rel="noopener"' in body


def test_числа_ответа_совпадают_с_тем_что_считает_обход() -> None:
    body = API.split("async def shop_recheck")[1].split("\n    async def")[0]
    for key in ('done.get("add")', 'done.get("price")', 'done.get("hide")',
                'done.get("show")'):
        assert key in body, f"{key} — ключ из plan_sync, другого не существует"
