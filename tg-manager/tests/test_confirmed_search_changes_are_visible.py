"""Мини-апп показывал ШУМНЫЕ оповещения о поиске и скрывал подтверждённые.

РАЗРЫВ. В продукте два ряда оповещений об одном и том же — о позициях ботов
в поиске Telegram, — и экран показывал ХУДШИЙ из двух.

`ranking_engine` пишет `ranking_alerts` по ОДНОМУ наблюдению: выдача Telegram
дрожит, бот то виден, то нет, и оповещение приходит на каждое дрожание. Это
и показывал раздел «🔔 Последние оповещения».

`services/search_observer` — конвейер ровно против этого: снимок → факт
наблюдения → сравнение состояний → событие (APPEARED / DISAPPEARED /
POSITION_CHANGED) → ОКНО ПОДТВЕРЖДЕНИЯ. Событие пишется неподтверждённым и
становится правдой только когда второе независимое наблюдение в течение
шести часов его повторит (`run_confirmation_pass`, `_CONFIRMATION_WINDOW`).
В этом весь смысл модуля: он отличает настоящее изменение от шума.

И эти подтверждённые события уходили ОДНИМ сообщением в Telegram и больше не
показывались нигде: `search_change_events` не читал ни один обработчик
мини-аппа и ни один экран. Владелец, пропустивший сообщение, восстановить
картину не мог.

ЧТО СТАЛО. `GET /api/miniapp/ranking/search_events` и раздел «✅
Подтверждённые изменения» на том же экране «Поиск Telegram», со страницами.

ЛОВУШКА. У `search_change_events` своего owner_id НЕТ (schema_v18), а
keyword_id — обычное целое, которое перебирают. Скоуп держит JOIN на
`tracked_keywords`: без него по чужому keyword_id отдавались бы чужие боты и
их позиции.
"""
from __future__ import annotations

import os
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[1]

import sys  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from miniapp_source import api_function, api_routes, miniapp_html  # noqa: E402

HTML = miniapp_html()
OBSERVER = (ROOT / "services" / "search_observer.py").read_text(encoding="utf-8")
HANDLER = api_function("ranking_search_events")


def _screen() -> str:
    i = HTML.index("async function loadRankingSearchEvents(")
    return HTML[i:HTML.index("function renderRankingChart(", i)]


def test_the_door_exists():
    assert "/api/miniapp/ranking/search_events" in api_routes(), (
        "подтверждённые изменения снова видны только в одном сообщении")


def test_only_confirmed_events_are_shown():
    """Неподтверждённое событие — это и есть шум, от которого модуль спасает."""
    assert "e.confirmed" in HANDLER, (
        "отдаются и неподтверждённые события — то есть тот самый шум, "
        "против которого написан весь конвейер")
    assert "_CONFIRMATION_WINDOW" in OBSERVER, (
        "окно подтверждения исчезло из движка — подтверждать стало нечем")
    assert "confirmed = FALSE" in OBSERVER, (
        "конвейер больше не пишет события неподтверждёнными")


def test_the_scope_is_held_by_the_join():
    """У событий своего owner_id нет — скоуп может держать только слово."""
    assert "JOIN tracked_keywords tk ON tk.id = e.keyword_id" in HANDLER, (
        "нет JOIN'а на слова — по чужому keyword_id отдадутся чужие боты")
    assert HANDLER.count("tk.owner_id = $1") >= 2, (
        "владелец проверен не в каждом запросе обработчика: итог считал бы "
        "чужие события")


def test_the_events_are_paged_with_a_tiebreaker():
    assert "LIMIT $2 OFFSET $3" in HANDLER, "события не листаются"
    assert "ORDER BY e.confirmed_at DESC, e.id DESC" in HANDLER, (
        "у событий одного прогона confirmed_at совпадает — страницы "
        "перемешаются")
    assert "moreBtn(RSE_ROWS.length, RSE_TOTAL" in HTML, "кнопки страниц нет"


def test_the_labels_come_from_the_server():
    assert "_SEARCH_EVENT_RU" in HANDLER or "_SEARCH_EVENT_RU" in (
        ROOT / "services" / "mini_app_ranking.py").read_text(encoding="utf-8")
    assert '"⚪ Изменение"' in (
        ROOT / "services" / "mini_app_ranking.py").read_text(encoding="utf-8"), (
        "неизвестный тип события уйдёт машинным словом")
    screen = _screen()
    assert "e.event_label" in screen, "подпись с сервера не используется"
    for key in ("APPEARED", "DISAPPEARED", "POSITION_CHANGED"):
        assert key in OBSERVER, f"тип {key} исчез из движка — списки разошлись"
    # Цвет по типу — это оформление, а не перевод: подписи экран не сочиняет.
    assert "Появился" not in screen and "Исчез" not in screen, (
        "экран сам переводит тип события — разойдётся с ботом")


def test_an_empty_section_is_an_answer_not_a_void():
    screen = _screen()
    assert "позиции держатся" in screen, (
        "пустой раздел показан пустотой, хотя «подтверждённых изменений не "
        "было» — это ответ")
    assert "errHtml(" in screen, "сбой запроса не отличается от «изменений нет»"


def test_the_section_is_on_the_screen_and_loads_with_it():
    assert 'id="rankingEvents"' in HTML, "раздела нет в разметке"
    i = HTML.index("async function loadRanking() {")
    body = HTML[i:i + 900]
    assert "loadRankingSearchEvents()" in body, (
        "раздел не грузится при открытии экрана — он пуст всегда")
