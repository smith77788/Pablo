"""Продажи, сценарии и «присылать каждый день» жили только в переписке с ботом.

РАЗРЫВ. `services/weekly_report` раз в неделю печатает владельцу три блока:
сводку организма, ПРОДАЖИ по валютам (заказы, оплаченные, выручка и выручка
за прошлый период) и ПРОГОНЫ СЦЕНАРИЕВ (зашло, дошло до цели, завершено,
сломалось). Экран «Пульс-отчёт» в мини-аппе показывал только первый блок:
двух других не было нигде.

Хуже с переключателем. «Присылать каждый день» (`set_daily`) существовал
ровно одной кнопкой под сообщением отчёта. Найти его можно было, только
отыскав то самое сообщение в переписке; через неделю сообщение уезжало
вверх, и настройка становилась недостижимой.

ЧТО СТАЛО. `GET /api/miniapp/organism/week` (продажи, сценарии, состояние
утренней сводки за выбранный период) и `POST /api/miniapp/organism/daily`
(включить/выключить), плюс блок на экране «Пульс-отчёт» с переключателем
периода день/неделя/месяц.

ПОЧЕМУ СУММУ ПОДПИСЫВАЕТ СЕРВЕР. Знак валюты знает `weekly_report._CUR_SIGN`,
и собери подпись экран сам — на новой валюте бот и мини-апп написали бы
разное. Поэтому `money_text` стала публичной, а в ответе есть и копейки, и
готовая строка.

ПОЧЕМУ ТЕЛО POST ПРОВЕРЯЕТСЯ НА НАЛИЧИЕ КЛЮЧА. `{}` от сорвавшегося разбора
JSON и `{"on": false}` — разные просьбы: первая ничего не просила, вторая
просила выключить. `bool(body.get("on"))` склеил бы их в «выключить», то есть
сбой разбора тихо отключал бы владельцу сводку.
"""
from __future__ import annotations

import os
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[1]

import sys  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from miniapp_source import api_routes, miniapp_source  # noqa: E402

HTML = miniapp_source()
PARSER = (ROOT / "services" / "mini_app_parser.py").read_text(encoding="utf-8")
ENGINE = (ROOT / "services" / "weekly_report.py").read_text(encoding="utf-8")


def _handler(name: str) -> str:
    body = PARSER[PARSER.index(f"async def {name}("):]
    cut = body.index("\n    async def ", 10) if "\n    async def " in body[10:] else len(body)
    tail = (body.index("\n    app.router.add_get")
            if "\n    app.router.add_get" in body else len(body))
    return body[:min(cut, tail)]


def test_both_doors_exist():
    routes = api_routes()
    for r in ("/api/miniapp/organism/week", "/api/miniapp/organism/daily"):
        assert r in routes, f"нет маршрута {r} — отчёт снова только в переписке"


def test_the_door_asks_the_engine_for_sales_and_scenarios():
    body = _handler("organism_week")
    for fn in ("sales_week", "scenarios_week", "daily_enabled"):
        assert fn in body, f"дверь не зовёт weekly_report.{fn}"
    assert "money_text" in body, (
        "сумма подписывается не движком — на новой валюте бот и мини-апп "
        "напишут разное"
    )


def test_the_money_label_lives_in_one_place():
    assert "def money_text(" in ENGINE, "публичной двери к подписи суммы нет"
    assert "_CUR_SIGN" in ENGINE
    # Знак валюты не продублирован на экране: иначе два интерфейса разойдутся.
    assert "_CUR_SIGN" not in HTML
    for sign in ("'₸'", '"₸"', "'₴'", '"₴"'):
        assert sign not in HTML, (
            "знак валюты зашит в мини-апп — подпись суммы должна приходить "
            "от движка"
        )


def test_an_empty_body_does_not_silently_turn_the_digest_off():
    body = _handler("organism_daily_toggle")
    assert '"on" not in body' in body, (
        "сорвавшийся разбор JSON отдаёт {}, и bool(body.get('on')) прочитает "
        "это как «выключить» — владельцу тихо отключат сводку"
    )
    assert "set_daily" in body, "переключатель не зовёт движок"


def test_the_screen_shows_all_three_blocks():
    assert 'id="digestWeek"' in HTML, "блоку недельного отчёта негде показаться"
    js = HTML[HTML.index("async function loadDigestWeek("):]
    js = js[:js.index("\nasync function toggleDigestDaily(")]
    for key in ("'sales'", "'scenarios'", "daily_enabled"):
        assert key in js, f"экран не читает {key} из ответа"
    assert "revenue_text" in js, "экран подписывает сумму сам"
    assert "toggleDigestDaily" in HTML, "переключателя утренней сводки нет"


def test_the_week_block_loads_with_the_screen():
    head = HTML[HTML.index("async function openDigest("):][:600]
    assert "loadDigestWeek();" in head, (
        "блок не грузится при открытии «Пульс-отчёта»"
    )
