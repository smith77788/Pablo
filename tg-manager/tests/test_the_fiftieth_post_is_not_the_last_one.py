"""Пятидесятый пост вирт.админа был последним, который вообще можно увидеть.

РАЗРЫВ (две ручки одного вида).

  • `/api/miniapp/va/posts` отдавала последние 50 публикаций без итога, а
    экран печатал «50 постов». У владельца, который публикует ежедневно, это
    выглядело как вся история, и посты старше пятидесятого были недостижимы:
    кнопки «показать ещё» не было, смещения ручка не понимала.
  • `/api/miniapp/content_cloner/history` отдавала последние 20 запусков
    ГОЛЫМ МАССИВОМ. Массив итога не несёт по форме, поэтому честным он стать
    не мог вовсе — не «забыли ключ», а нечему было его положить.

Отдельная ловушка смены формы ответа: экран мини-аппа кэшируется Telegram'ом,
и старый экран, получив вместо массива конверт, остался бы с пустым списком.
Поэтому оба вида читает общая дверь `listOf`, и проверка на это есть ниже.

Вторая ловушка — порядок. `ORDER BY created_at DESC` без однозначного
довеска: два запуска в одну секунду, и страницы по смещению начинают
повторять и терять строки.
"""
from __future__ import annotations

import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VA = open(os.path.join(ROOT, "services", "mini_app_va.py"), encoding="utf-8").read()

import sys  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from miniapp_source import api_function, miniapp_source  # noqa: E402

HTML = miniapp_source()
CLONER = api_function("content_cloner_history")


def _va_posts() -> str:
    i = VA.index("def va_posts(")
    return VA[i:VA.index("\n    async def ", i + 10)]


def _screen(name: str) -> str:
    i = HTML.index("async function " + name + "(")
    return HTML[i:HTML.index("\n}\n", i)]


# ── Сервер: страница и итог ────────────────────────────────────────────────

def test_the_posts_route_takes_a_page_and_counts_the_whole_history():
    body = _va_posts()
    assert "_list_offset(request)" in body, "ручка не понимает смещения"
    assert "LIMIT $2 OFFSET $3" in body, "страница не берётся смещением"
    assert "COUNT(*) FROM va_channel_posts" in body, (
        "итог не считается — экран снова напечатает длину страницы")
    assert "_page_meta(offset," in body, "конверт страницы считается от нуля"


def test_the_cloner_history_answers_with_an_envelope_not_a_bare_array():
    assert "_json_resp([dict(r) for r in rows])" not in CLONER, (
        "ответ снова голый массив: итогу некуда лечь")
    assert '"items": items' in CLONER and '"total": total' in CLONER
    assert "COUNT(*) FROM operation_queue" in CLONER, "итог не считается"
    assert "LIMIT $2 OFFSET $3" in CLONER, "страница не берётся смещением"


def test_both_pages_order_without_ties():
    """Довесок к сортировке: без него страницы повторяют и теряют строки."""
    assert "ORDER BY created_at DESC, id DESC" in CLONER, (
        "у истории клонирований нет однозначного довеска в сортировке")
    assert "ORDER BY p.published_at DESC, p.id DESC" in _va_posts(), (
        "у истории постов нет однозначного довеска в сортировке")


def test_the_count_failure_does_not_pass_for_zero():
    """`_safe_count` отдаёт None при сбое: ноль прочитался бы как «пусто»."""
    assert "_safe_count(" in CLONER and "_safe_count(" in _va_posts()


# ── Экран: кнопка, честное число и совместимость с кэшем ───────────────────

def test_the_posts_screen_pages_and_names_the_total():
    body = _screen("openVaPosts")
    assert "offset='+VAP_ROWS.length" in body, "догрузка идёт без смещения"
    assert "VAP_ROWS.concat(" in body, "страница не доклеивается"
    assert "moreBtn(posts.length, vapTotal, 'openVaPosts(1)')" in body, (
        "кнопки «показать ещё» нет — посты за потолком недостижимы")
    assert "totalOf(d, posts)" in body, (
        "счётчик снова называет длину показанной страницы")
    assert re.search(r"\nlet VAP_ROWS = \[\];", HTML), (
        "накопитель страниц не объявлен — ReferenceError на экране")


def test_the_cloner_screen_reads_both_shapes_of_the_answer():
    body = _screen("loadClonerHistory")
    assert "listOf(d,'items')" in body, (
        "экран читает только новый вид ответа: закэшированный Telegram'ом "
        "старый экран остался бы с пустым списком")
    assert "Array.isArray(rows) ? rows : []" not in body
    assert "+ CLONER_HIST.length" in body, "догрузка идёт без смещения"
    assert "moreBtn(rows.length, total, 'loadClonerHistory(1)')" in body


def test_a_second_page_does_not_wipe_the_first():
    """`loadClonerHistory(1)` обязана ДОКЛЕИВАТЬ, а не начинать заново."""
    body = _screen("loadClonerHistory")
    i = body.index("if (!more)")
    head = body[i:body.index("try {", i)]
    assert "CLONER_HIST = []" in head, "без сброса первый заход доклеится к прошлому"
    assert "CLONER_HIST = CLONER_HIST.concat(" in body
    va = _screen("openVaPosts")
    assert "if (!more) { VAP_ROWS = [];" in va
