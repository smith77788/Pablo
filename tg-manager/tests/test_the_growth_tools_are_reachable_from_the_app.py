"""Круг 32, улучшение 1: счётчики денег достижимы из приложения.

Эти инструменты жили только командой в боте: владелец, который открывает
мини-апп, про них не знал вовсе. Границы, которые здесь стерегутся:

  * у экрана есть плитка в разделе «Продажи» и описание в каталоге функций;
  * каждая строка экрана ведёт в НАСТОЯЩУЮ дверь бота: у start-параметра есть
    обработчик;
  * без имени бота кнопки не притворяются рабочими — показана команда;
  * справочник инструментов не платит байтами первого открытия: он внутри
    функции, а не на верхнем уровне модуля.
"""
from __future__ import annotations

import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[1]
SCREEN = ROOT / "mini_app" / "screens" / "sales_growth.js"
INDEX = ROOT / "mini_app" / "index.html"


def _params() -> list[str]:
    body = SCREEN.read_text(encoding="utf-8")
    return re.findall(r"\['([a-z]+)', '", body)


def test_плитка_и_описание_на_месте():
    page = INDEX.read_text(encoding="utf-8")
    assert 'onclick="openSalesGrowth()"' in page
    assert '<div class="mgmt-tile-lbl">Рост продаж</div>' in page
    assert "'Рост продаж':" in page, "без описания плитка нема в каталоге функций"
    assert '<script src="screens/sales_growth.js"></script>' in page
    from services import task_sections as ts
    assert ts.section_of_tile("Рост продаж").key == "sales"


def test_каждая_строка_ведёт_в_настоящую_дверь():
    params = _params()
    assert len(params) >= 10, f"инструментов в списке мало: {params}"
    handlers = "\n".join(
        p.read_text(encoding="utf-8") for p in (ROOT / "bot" / "handlers").glob("*.py"))
    for param in params:
        assert f'F.args == "{param}"' in handlers, (
            f"у строки «{param}» нет двери в боте: ссылка вела бы в никуда")


def test_без_имени_бота_кнопки_не_притворяются():
    body = SCREEN.read_text(encoding="utf-8")
    assert "window._botUsername" in body
    assert "отправьте команду боту сами" in body
    assert "Кнопок, которые никуда не ведут, здесь нет." in body


def test_справочник_не_платит_первым_открытием():
    body = SCREEN.read_text(encoding="utf-8")
    top = body.split("function growthRows", 1)[0]
    assert "GROWTH_TOOLS" not in top, (
        "справочник на верхнем уровне попадёт в первое открытие: держите его "
        "внутри функции")


def test_цифры_приходят_в_приложение_а_не_только_в_бота():
    body = SCREEN.read_text(encoding="utf-8")
    assert "/api/miniapp/sales_growth/summary" in body
    assert "growthKpi" in body
    assert "Цифры сейчас не" in body, "сбой запроса не должен выглядеть нулём"
    page = INDEX.read_text(encoding="utf-8")
    assert 'id="growthKpi"' in page
    snapshot = (ROOT / "tests" / "miniapp_routes_snapshot.txt").read_text(encoding="utf-8")
    assert "GET /api/miniapp/sales_growth/summary" in snapshot, (
        "новый маршрут обязан попасть в снимок тем же коммитом")


def test_сводка_считается_по_владельцу():
    api = (ROOT / "services" / "mini_app_sales_growth.py").read_text(encoding="utf-8")
    assert "_get_uid(request)" in api and "Требуется вход" in api
    assert "int(uid)" in api, "запрос обязан быть по владельцу входа"
    assert "money" in api, "суммы отдаём по валютам, а не одной цифрой"


def test_ждущие_клиенты_ведут_во_входящие():
    body = SCREEN.read_text(encoding="utf-8")
    assert "openInboxWaiting()" in body, "с числом ждущих должно быть что делать"
    assert "кликабельными не притворяются" in body
    inbox = (ROOT / "mini_app" / "screens" / "crm_inbox.js").read_text(encoding="utf-8")
    assert "function openInboxWaiting()" in inbox, "дверь во «Входящие» должна быть настоящей"
