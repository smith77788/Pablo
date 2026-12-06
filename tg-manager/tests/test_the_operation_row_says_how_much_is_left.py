"""«Сколько ещё» считалось, обновлялось — и не показывалось в списке.

РАЗРЫВ. В строке идущей операции стояли два числа: сделано из сколько и
«всего с создания». Сколько ОСТАЛОСЬ — не стояло, хотя всё для этого было
написано:

* `_opEta(done, total, startedAt)` — оценка по достигнутой скорости;
* `_opEtaSpan(o)` — та же оценка, обёрнутая в `<span data-op-eta=…>`;
* живой пересчёт: обновлятор прогресса ищет `[data-op-eta="<id>"]` и
  пересчитывает оценку вместе с числами, «иначе она застывала бы на момент
  открытия экрана».

Не хватало одного: `_opEtaSpan` не звал НИКТО. Значит разметки с
`data-op-eta` в списке не возникало, и аккуратный пересчёт каждый раз
находил ноль элементов и работал впустую. Оценку видно было только в живой
полосе одной операции (`screens/op_live_bar.js`), то есть в списке на вопрос
«успеет ли до вечера» ответа не было.

Это класс «функция есть, провод не доведён», и его особая примета — рядом
живёт код, который ЖДЁТ результата этой функции. Такой код и доказывает, что
функцию писали для дела, а не на будущее.
"""
from __future__ import annotations

import os
import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[1]

import sys  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from miniapp_source import miniapp_html, screen_files  # noqa: E402

HTML = miniapp_html()


def test_the_row_renders_the_estimate():
    assert "_opEtaSpan(o)" in HTML, (
        "строка операции снова не звонит оценку — разметки с data-op-eta не "
        "возникнет, и живой пересчёт будет работать впустую")
    # Именно в строке списка, а не где-нибудь.
    i = HTML.index('<span data-op-cnt="${o.id}">')
    assert "_opEtaSpan(o)" in HTML[i:i + 400], (
        "оценка вызвана не в строке списка операций")


def test_the_card_shows_it_too():
    """Сторож `test_operation_eta` требовал оценку на ОБОИХ экранах, и оба
    были без неё: `_opEtaSpan` не звали ни из списка, ни из карточки."""
    card = HTML[HTML.index("async function openOpDetail("):][:6000]
    assert "_opEtaSpan(o)" in card, (
        "в карточке операции нет оценки — на вопрос «успеет ли» карточка "
        "отвечает только числом сделанного")


def test_the_estimate_is_still_recalculated_live():
    """Пересчёт — половина смысла: застывшая оценка хуже отсутствующей."""
    assert 'data-op-eta="' in HTML, "обёртка оценки исчезла"
    assert re.search(r'\[data-op-eta="\'\s*\+\s*id', HTML) or \
        '[data-op-eta="' in HTML, "живой пересчёт больше не ищет оценку"
    i = HTML.index('[data-op-eta="')
    assert "_opEta(" in HTML[i:i + 300], (
        "пересчёт нашёл элемент, но не считает оценку заново")


def test_the_estimate_is_only_for_a_running_operation():
    """У завершённой «ещё 5 минут» — ложь, у не начавшейся — выдумка."""
    i = HTML.index("function _opEtaSpan")
    body = HTML[i:i + 300]
    assert "o.status !== 'running'" in body, (
        "оценка показывается не только у идущей операции")


def test_the_estimate_waits_for_enough_evidence():
    """Скорость по трём секундам — не скорость."""
    i = HTML.index("function _opEta(")
    body = HTML[i:HTML.index("function _opEtaSpan")]
    assert "sec >= 30" in body, (
        "оценка считается по слишком короткому отрезку и будет прыгать")
    assert "меньше минуты" in body, "оценка без русских слов"


def test_no_dead_twin_of_the_live_code_came_back():
    """Рядом лежали три мёртвые копии; удобный дубль ждёт, пока его выберут."""
    names = ("deleteCmd", "_opSpeed", "renderLoadMore")
    src = HTML + "\n".join(p.read_text(encoding="utf-8") for p in screen_files())
    for name in names:
        assert f"function {name}" not in src, (
            f"{name} вернулась: у неё есть живой эквивалент "
            "(confirmBotCommandRemoval / moreBtn), и дубль однажды выберут "
            "вместо него")
