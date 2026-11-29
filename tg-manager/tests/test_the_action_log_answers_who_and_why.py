"""Журнал действий: отбор, поиск и честная подпись о том, по чему он идёт.

РАЗРЫВ. `operation_log` писался всегда — каждая цель, каждый отказ. Ручка
`/api/miniapp/audit` отдавала его страницами, и её НЕ ЗВАЛ никто: во всём
мини-аппе не было ни одной кнопки к журналу. Владелец видел итог операции
(«приглашено 12 из 20») и не мог узнать, кого именно не пригласило и почему,
— шёл спрашивать это у поддержки. Экран `s-actionlog` эту дверь открывает.

Отбор и поиск идут по УЖЕ загруженным страницам: ручка не принимает ни
исход, ни строку. Значит, подпись обязана говорить, по чему именно считает,
иначе «не удалось: 3» прочитается как «всего три неудачи», а не «три среди
пятидесяти загруженных из двухсот».

Проверка гоняет настоящие функции экрана через node: переписанная в тест
логика отбора проверяла бы тест, а не экран.
"""
from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = (ROOT / "mini_app" / "screens" / "action_log.js").read_text(encoding="utf-8")
HTML = (ROOT / "mini_app" / "index.html").read_text(encoding="utf-8")


def _fn(name: str) -> str:
    m = re.search(r"\n(?:async )?function " + name + r"\([\s\S]*?\n}\n", SRC)
    assert m, f"функция {name} не найдена"
    return m.group(0)


def _node(js: str):
    out = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


_ROWS = [
    {"op_id": 1, "status": "ok", "target": "@alpha", "op_type": "invite", "message": ""},
    {"op_id": 1, "status": "failed", "target": "@beta", "op_type": "invite",
     "message": "Privacy settings"},
    {"op_id": 2, "status": "skipped", "target": "@gamma", "op_type": "broadcast",
     "message": "уже в канале"},
]


def _visible(verdict: str, query: str):
    js = (
        "let AL_ROWS = " + json.dumps(_ROWS) + ";\n"
        "let AL_VERDICT = " + json.dumps(verdict) + ";\n"
        "let AL_QUERY = " + json.dumps(query) + ";\n"
        + _fn("_alVisible")
        + "console.log(JSON.stringify(_alVisible().map(r => r.target)))"
    )
    return _node(js)


def test_the_verdict_filter_keeps_only_that_outcome():
    assert _visible("", "") == ["@alpha", "@beta", "@gamma"]
    assert _visible("failed", "") == ["@beta"]
    assert _visible("skipped", "") == ["@gamma"]


def test_the_search_looks_at_the_reason_too():
    """«Почему не удалось» — это текст причины, и искать надо и по нему."""
    assert _visible("", "privacy") == ["@beta"]
    assert _visible("", "@gamma") == ["@gamma"]
    # Регистр и язык: владелец набирает как придётся.
    assert _visible("", "УЖЕ В КАНАЛЕ") == ["@gamma"]
    assert _visible("", "ничего такого") == []


def test_the_filter_says_what_it_counted():
    """Подпись при отборе называет и найденное, и объём, по которому искали."""
    js = (
        "let AL_ROWS = " + json.dumps(_ROWS) + ";\n"
        "let AL_VERDICT = 'failed';\nlet AL_QUERY = '';\n"
        "let AL_PAGE = {total: 200, has_more: true};\n"
        "const num = n => String(n);\n"
        "const UI = {more: o => '[more shown=' + o.shown + ' total=' + o.total + ']'};\n"
        + _fn("_alVisible") + _fn("_alMoreHtml")
        + "console.log(JSON.stringify(_alMoreHtml()))"
    )
    out = _node(js)
    assert "1 из 3 загруженных" in out, out
    # И общий итог с сервера не теряется: «загружено 3 из 200».
    assert "total=200" in out, out


def test_without_a_filter_there_is_no_misleading_note():
    js = (
        "let AL_ROWS = " + json.dumps(_ROWS) + ";\n"
        "let AL_VERDICT = '';\nlet AL_QUERY = '';\n"
        "let AL_PAGE = {total: 3, has_more: false};\n"
        "const num = n => String(n);\n"
        "const UI = {more: o => '[more]'};\n"
        + _fn("_alVisible") + _fn("_alMoreHtml")
        + "console.log(JSON.stringify(_alMoreHtml()))"
    )
    assert _node(js) == "[more]"


def test_a_failed_team_list_does_not_wipe_the_log():
    """Состав команды — дополнение: его сбой не стирает уже показанные строки."""
    body = _fn("loadActionLogTeam")
    assert "AL_MEMBERS = []" in body, "при сбое список команды остаётся null и запрос повторится"
    assert "txt('alList'" not in body, "сбой состава команды не должен трогать журнал"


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
