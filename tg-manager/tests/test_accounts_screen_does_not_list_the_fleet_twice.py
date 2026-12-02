"""Экран «Аккаунты» не показывает каждый аккаунт дважды подряд.

Жалоба владельца 01.12.2026 («дублирование в экране аккаунтов», три снимка):
раздел «💓 Пульс парка» печатал карточкой КАЖДЫЙ аккаунт («Ирина — выбыл»,
«Ssss — готов», «Елена — готов»… все 34), а сразу под ним шёл основной
список экрана с теми же 34 аккаунтами. Пульс нужен, чтобы объяснить, почему
аккаунт НЕ возьмут, — готовым без оговорок объяснять нечего, их видно в
основном списке. Теперь пульс просит у сервера только аккаунты с проблемой
или оговоркой (`problems=1`), а сводка по-прежнему считается по всему парку.
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCREEN = (ROOT / "mini_app" / "screens" / "accounts_list.js").read_text(encoding="utf-8")
FLEET = (ROOT / "services" / "mini_app_fleet.py").read_text(encoding="utf-8")


def test_pulse_asks_only_for_accounts_with_something_to_explain():
    load = SCREEN[SCREEN.index("async function loadFleetPulse("):]
    load = load[:load.index("\n}\n")]
    assert "problems=1" in load


def test_server_filters_ready_accounts_out_but_keeps_the_summary_whole():
    body = FLEET[FLEET.index("async def fleet_pulse("):]
    body = body[:body.index("app.router.add_get")]
    assert 'request.query.get("problems")' in body
    assert 'a.get("state") != "ready" or a.get("hint")' in body
    # Сводка — по всем состояниям, а не по отфильтрованной странице.
    assert "_fp.summarize(states)" in body


def test_all_ready_fleet_gets_one_line_not_an_empty_pulse():
    render = SCREEN[SCREEN.index("function _fpRender("):]
    assert "возьмут операции — объяснять нечего" in render


def test_pulse_does_not_repeat_the_status_tiles_as_a_second_grid():
    """Второй сетки счётчиков под плитками состояний нет (жалоба 01.12.2026).

    Сверху экрана уже стоят плитки Все / Активных / Кулдаун / Спамблок /
    Заблокированы / Мёртвые; пульс печатал под ними свои четыре плитки
    (Возьмут операции / На паузе / Нужна починка / Выбыли), и владелец видел
    «два одинаковых экрана». Пульс оставляет одну строку с тем, чего у плиток
    нет, — сколько аккаунтов операции реально возьмут.
    """
    render = SCREEN[SCREEN.index("function _fpRender("):]
    render = render[:render.index("\n}\n")]
    assert "UI.stats(" not in render
    assert "Операции возьмут" in render
