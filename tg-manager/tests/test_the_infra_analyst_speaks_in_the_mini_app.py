"""ИИ-аналитик инфраструктуры отвечал только в Telegram-боте.

РАЗРЫВ. `services/infra_copilot` — самый большой разбор в продукте (шесть
анализаторов: доверие аккаунтов, прокси, очередь операций, запас мощности,
память, время суток). У каждого вывода есть причина («почему это проблема») и
рекомендация («что делать»). Дверь к нему была ОДНА, в боте
(`bot/handlers/infra_analytics.py`). Экран «Инфраструктура» в мини-аппе
показывал пулы, аудит и пять счётчиков — то есть СОСТОЯНИЕ, — и ни одного
вывода: почему доверие падает и что с этим делать, там не было написано
нигде.

ЧТО СТАЛО. `GET /api/miniapp/infra/copilot` и раздел «ИИ-аналитик» на том же
экране: разбор по кнопке, выводы со страницами, подписи важности и области —
на сервере.

ПОЧЕМУ ПО КНОПКЕ. Шесть анализаторов — это десятки запросов. Повесь их на
открытие экрана, и «Инфраструктура» открывалась бы заметно дольше ради
данных, которые нужны не каждый раз.

ПОЧЕМУ СЧЁТЧИКИ ВАЖНОСТИ — ПО ВСЕМУ РАЗБОРУ. Выводы листаются, и счётчик
«критичных», посчитанный по показанной странице, превращался бы в ноль от
прокрутки — то есть самая тревожная цифра экрана зависела бы от того, куда
владелец пролистал.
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
ENGINE = (ROOT / "services" / "infra_copilot.py").read_text(encoding="utf-8")


def _handler() -> str:
    i = INFRA.index("async def infra_copilot_report(")
    return INFRA[i:INFRA.index("async def infra_analytics_overview(", i)]


def test_the_analyst_has_a_door():
    assert "/api/miniapp/infra/copilot" in api_routes(), (
        "разбор инфраструктуры снова только в боте")


def test_the_handler_asks_the_engine():
    body = _handler()
    assert "_ic.run_full_analysis(pool, uid)" in body, (
        "разбор считается не движком — второй источник правды")
    assert "uid" in body and "_get_uid(request)" in body


def test_the_severity_counters_cover_the_whole_report():
    body = _handler()
    assert '"by_severity"' in body, "счётчиков важности нет"
    i = body.index('"by_severity"')
    assert "for i in rows" in body[i:i + 200], (
        "счётчики считаются по странице — «критичных» поедет от прокрутки")
    assert '"total": total' in body and "total = len(rows)" in body


def test_the_labels_come_from_the_server():
    body = _handler()
    assert "_COPILOT_SEV_RU" in body and "_COPILOT_CAT_RU" in body
    assert '"⚪ Без оценки"' in body, "неизвестная важность уйдёт машинным словом"
    for key in ("critical", "warning", "info", "opportunity"):
        assert key in INFRA, f"важность {key} неизвестна мини-аппу"
        assert key in ENGINE, f"важность {key} исчезла из движка — списки разошлись"


def test_the_screen_does_not_analyse_on_open():
    i = SCREEN.index("async function openInfra(")
    body = SCREEN[i:SCREEN.index("// ИИ-аналитик инфраструктуры", i)]
    assert "/infra/copilot" not in body, (
        "разбор идёт при открытии экрана — это десятки запросов на каждый вход")
    assert 'onclick="infraCopilot()"' in HTML, "кнопки разбора нет"
    assert 'id="infraCopilot"' in HTML, "раздела нет в разметке"


def test_the_screen_shows_why_and_what_to_do():
    i = SCREEN.index("function _infraCopilotRender(")
    body = SCREEN[i:SCREEN.index("function infraPoolOpen(", i)]
    assert "r.explanation" in body, "«почему это проблема» не показывается"
    assert "r.recommendation" in body, "«что делать» не показывается"
    assert "r.severity_label" in body and "r.category_label" in body
    assert "moreBtn(ICO_ROWS.length, ICO_TOTAL" in body, "выводы не листаются"
    assert "sev.critical" in body, "счётчик критичных не выводится"


def test_an_empty_report_is_not_called_everything_is_fine_by_accident():
    """Движок fail-soft: при сбое анализатора он отдаёт пустой список."""
    i = SCREEN.index("function _infraCopilotRender(")
    body = SCREEN[i:SCREEN.index("function infraPoolOpen(", i)]
    assert "Разбор не нашёл проблем" in body, (
        "пустой разбор показывается пустотой, а не ответом")
    # Ошибка запроса обязана выглядеть ошибкой, а не «всё хорошо».
    j = SCREEN.index("async function infraCopilot(")
    load = SCREEN[j:i]
    assert "errHtml(" in load, "сбой запроса не отличается от «проблем нет»"
