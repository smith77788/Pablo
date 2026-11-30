"""Цифра «можно ли сейчас запускать массовое» была только в боте.

РАЗРЫВ. `services/infra_pressure` считает балл 0–100 по кулдаунам,
ограничениям, плотности флуда, глубине очереди операций, сбоям прокси и
падению доверия — единственная цифра продукта, которая отвечает на вопрос
«можно ли сейчас запускать массовое». Дверей к ней было три, и все в боте
(`bot/handlers/infra_analytics.py`, `health_dashboard.py`, `start.py`).
`services/infra_advisor` проверяет флот правилами и отдаёт готовую русскую
карточку «что не так и куда идти чинить» — дверей две, обе в боте.

В мини-аппе — основном интерфейсе продукта — не было ни одной: массовые
операции запускались вслепую.

ЧТО СТАЛО. `GET /api/miniapp/infra/pressure` (балл, составляющие, разрез по
пулам) грузится при открытии экрана «Инфра»; `GET /api/miniapp/infra/advice`
— по кнопке, потому что правила ходят в базу десятком запросов.

ПОЧЕМУ «failed» ОТДЕЛЬНЫМ КЛЮЧОМ. `compute_pressure` fail-soft: при сбое он
отдаёт `score: 0` с ключом `error`. Ноль на шкале читается как «всё
спокойно» — то есть ровно наоборот тому, что произошло. Экран обязан
отличать «запас есть» от «посчитать не вышло».

ПОЧЕМУ ВЕСА НЕ ПОВТОРЯЕМ. Экран показывает составляющие, которые отдал
движок, и не считает их сам: иначе первая же правка весов разведёт бота и
мини-апп.
"""
from __future__ import annotations

import os
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[1]

import sys  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from miniapp_source import api_routes, miniapp_html  # noqa: E402

HTML = miniapp_html()
INFRA = (ROOT / "services" / "mini_app_infra.py").read_text(encoding="utf-8")
SCREEN = (ROOT / "mini_app" / "screens" / "infra.js").read_text(encoding="utf-8")
PRESSURE = (ROOT / "services" / "infra_pressure.py").read_text(encoding="utf-8")


def _handler(name: str) -> str:
    body = INFRA[INFRA.index(f"async def {name}("):]
    cut = body.index("\n    async def ", 10) if "\n    async def " in body[10:] else len(body)
    tail = body.index("\n    app.router.add_get") if "\n    app.router.add_get" in body else len(body)
    return body[:min(cut, tail)]


def test_both_doors_exist():
    routes = api_routes()
    for r in ("/api/miniapp/infra/pressure", "/api/miniapp/infra/advice"):
        assert r in routes, f"нет маршрута {r} — цифра и советы снова только в боте"


def test_the_door_asks_the_engine_for_the_score():
    body = _handler("infra_pressure_score")
    assert "compute_pressure" in body, "дверь считает балл сама, а не движком"
    assert "compute_pool_pressure" in body, "нет разреза по пулам"


def test_a_failed_computation_is_not_shown_as_calm():
    """Ноль баллов при сбое — худшая из возможных неправд на этой шкале."""
    body = _handler("infra_pressure_score")
    assert '"failed"' in body, (
        "сбой подсчёта не назван отдельным ключом: движок fail-soft отдаёт "
        "score=0, и экран покажет «запас есть» вместо «посчитать не вышло»"
    )
    assert 'data.get("error")' in body, "«failed» считается не по ключу движка"
    assert "d.failed" in SCREEN, "экран не различает сбой и спокойствие"


def test_the_screen_shows_the_engines_components_and_not_its_own_weights():
    body = SCREEN[SCREEN.index("async function infraPressure("):]
    body = body[:body.index("\nfunction infraPressureHint(")]
    assert "listOf(d, 'components')" in body, (
        "экран не показывает составляющие, которые отдал движок"
    )
    for w in ("0.25", "0.15", "0.20", "0.10"):
        assert w not in body, (
            f"вес {w} повторён на экране — первая правка весов в движке "
            "разведёт бота и мини-апп"
        )


def test_the_pressure_loads_when_the_screen_opens():
    head = SCREEN[SCREEN.index("async function openInfra("):][:900]
    assert "infraPressure();" in head, (
        "давление не грузится при открытии «Инфры» — массовое снова "
        "запускается вслепую"
    )


def test_the_advice_is_paged_and_counted_over_the_whole_list():
    body = _handler("infra_advice")
    assert "get_recommendations" in body, "советы собираются не движком"
    assert "_page_meta" in body, "советы отдаются без страниц"
    line = next(ln for ln in body.splitlines() if '"by_severity"' in ln)
    assert "page" not in line, (
        "счётчики важности посчитаны по показанной странице — «критичных: 2» "
        "обнулится от прокрутки"
    )


def test_both_sections_have_a_place_and_a_russian_title():
    infra = HTML[HTML.index('id="s-infra"'):]
    infra = infra[:infra.index('id="s-infraaudit"')]
    assert 'id="infraPressure"' in infra and 'id="infraAdvice"' in infra, (
        "разделам давления и советов негде показаться"
    )
    assert "Давление на инфраструктуру" in infra
    assert "Что советует починить" in infra


def test_the_engine_still_labels_the_levels_in_russian():
    for word in ("Норма", "Умеренная", "Высокая", "Критическая"):
        assert word in PRESSURE, (
            f"подпись уровня «{word}» исчезла из движка — экран покажет балл "
            "без слов"
        )
