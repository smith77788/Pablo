"""Журнал действий: отбор, поиск и честная подпись о том, по чему он идёт.

РАЗРЫВ. `operation_log` писался всегда — каждая цель, каждый отказ. Ручка
`/api/miniapp/audit` отдавала его страницами, и её НЕ ЗВАЛ никто: во всём
мини-аппе не было ни одной кнопки к журналу. Владелец видел итог операции
(«приглашено 12 из 20») и не мог узнать, кого именно не пригласило и почему,
— шёл спрашивать это у поддержки. Экран `s-actionlog` эту дверь открывает.

Фильтры применяются ко всем строкам владельца за неделю. Проверку
действительного SQL и сценария в Chromium выполняют отдельные скрипты deploy.
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = (ROOT / "mini_app" / "screens" / "action_log.js").read_text(encoding="utf-8")
HTML = (ROOT / "mini_app" / "index.html").read_text(encoding="utf-8")


def _fn(name: str) -> str:
    m = re.search(r"\n(?:async )?function " + name + r"\([\s\S]*?\n}\n", SRC)
    assert m, f"функция {name} не найдена"
    return m.group(0)


def test_lookup_is_server_scoped_and_pageable():
    body = _fn("loadActionLog")
    assert "q:AL_QUERY,verdict:AL_VERDICT" in body
    assert "AL_PAGE=d.page" in body
    assert "session===_editorAuth()" in body and "seq===alSeq" in body
    assert "editorScope:session" in body and "editorActive:visible" in body


def test_picker_exposes_native_actions_and_pressed_state():
    picker = _fn("_alFilters")
    assert '<button type="button"' in picker and "aria-pressed" in picker


def test_a_failed_team_list_has_its_own_retry():
    body = _fn("loadActionLogTeam")
    assert "errHtml(" in body and "loadActionLogTeam()" in body
    assert "txt('alList'" not in body
    assert "loadActionLogTeam" not in _fn("loadActionLog")


def test_the_screen_has_a_way_in_and_its_script():
    assert 'id="s-actionlog"' in HTML, "экрана журнала нет в index.html"
    assert "openActionLog()" in HTML, "к журналу нет ни одной кнопки"
    assert '<script src="screens/action_log.js"></script>' in HTML, "скрипт экрана не подключён"
    # Порядок подключения: журнал берёт nfDayLabel у ленты уведомлений.
    assert HTML.index('screens/notifications_feed.js') < HTML.index('screens/action_log.js')


def test_the_log_asks_for_pages_not_for_everything():
    body = _fn("loadActionLog")
    assert "p.set('limit'" in body and "p.set('offset'" in body, (
        "журнал запрошен без страницы — двести строк одной массовой операции "
        "обрежутся молча")
    assert "d.page" in body, "конверт страницы не читается — «есть ещё» будет выдумкой"



def test_the_more_button_passes_a_function_name_not_code():
    body = _fn("_alMoreHtml")
    assert "fn: 'loadMoreActionLog'" in body
    assert "function loadMoreActionLog() { loadActionLog(true); }" in SRC
