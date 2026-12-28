"""Выбор ботов для сценария идёт по ВСЕМ ботам, а не по странице кэша.

Окно «Боты сценария» выбирало из кэша `BOTS` и искало по нему же — своим
`toLowerCase().includes(q)`. Кэш приходит страницей (ручка `/api/miniapp/bots`
отдаёт 500 по умолчанию), поэтому у владельца с бот-фермой бот за потолком
страницы для сценария НЕ СУЩЕСТВОВАЛ: в списке его нет, поиск по нему отвечает
«Ничего не найдено», и отметить его нечем. Сценарий молча работал не на тех
ботах, что выбрал владелец.

Вторая половина того же окна: пустой кэш встречал владельца советом
«Сначала загрузите боты» — последовать ему с этого экрана было нельзя, кнопки
загрузки там нет.

Теперь окно грузит список само и берёт его целиком (потолок ручки — 5000), а
«Ничего не найдено» называет, среди скольких искали.
"""

from __future__ import annotations

import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parent.parent
# Экран разъехался по screens/*.js: читаем весь исходник приложения.
from tests.miniapp_source import miniapp_everything  # noqa: E402

HTML = miniapp_everything()

from tests.miniapp_source import js_function  # noqa: E402


def _picker(*, code_only: bool = False) -> str:
    """Тело окна по ГРАНИЦАМ функции, а не окном фиксированной длины: окно
    промахнулось бы при первом сдвиге кода, и «искомого нет» стало бы
    правдой само собой."""
    body = js_function("openWfBotsModal")
    if not code_only:
        return body
    # Комментарий рассказывает о прошлом поведении теми же словами, поэтому
    # проверку «так больше не делают» ведём по КОДУ, без строк пояснений.
    return "\n".join(l for l in body.splitlines() if not l.strip().startswith("//"))


def test_the_picker_loads_the_list_itself():
    body = _picker(code_only=True)
    assert "Сначала загрузите боты" not in body, (
        "окно снова советует загрузить боты вместо того, чтобы загрузить их")
    # Число больше не пишется руками: все выпадашки ботов берут один
    # BOT_PICK_LIMIT (круг 31). Проверяем и вызов, и само значение имени.
    assert "/api/miniapp/bots?limit=' + BOT_PICK_LIMIT" in body, (
        "окно выбирает из страницы кэша: бот за её потолком отметить нечем")
    assert "const BOT_PICK_LIMIT = 5000" in HTML, (
        "BOT_PICK_LIMIT больше не равен потолку ручки (max_val=5000)")
    assert "async function openWfBotsModal" in HTML, (
        "загрузка без await — окно откроется раньше, чем приедет список")


def test_the_picker_knows_when_the_cache_is_a_page():
    assert "let BOTS_TOTAL" in HTML, "общего числа ботов фронт не знает"
    assert "BOTS_TOTAL > BOTS.length" in _picker(), (
        "окно не сверяет кэш с общим числом и верит неполному списку")


def test_the_empty_answer_says_among_how_many_it_looked():
    render = js_function("_wfBotsRender")
    assert "Ничего не найдено среди ' + num(BOTS.length)" in render, (
        "«Ничего не найдено» не называет, среди скольких искали")


def test_the_search_is_still_the_same_one_filter():
    """Поиск и «отметить все» обязаны отбирать одинаково."""
    render = js_function("_wfBotsRender") + js_function("_wfBotsAll")
    forms = re.findall(r"BOTS\s*\n?\s*\.?filter\(b => !q \|\|", render)
    assert len(forms) >= 2, (
        f"список и «отметить все» отбирают по-разному: форм отбора {len(forms)}")
