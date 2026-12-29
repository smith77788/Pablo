"""«Итоги» видят простаивающий флот — теми же числами, что и дневная сводка.

Сводка по флоту приходит сообщением утром, и это хорошо ровно до вечера:
сообщение пролистали — и простаивающие аккаунты видит только тот, кто сам
откроет экран флота и сосчитает. «Итоги» держат это, пока причина не убрана.

Главное правило закреплено здесь: срез берётся ТОТ ЖЕ, что у сводки. Второй
запрос по тем же таблицам разошёлся бы с первым, и владелец увидел бы «без
прокси 4» в сообщении и «без прокси 7» на экране — и перестал бы верить обоим.
"""
from __future__ import annotations

import pathlib

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
DASH = (ROOT / "services" / "mini_app_dashboard.py").read_text("utf-8")
JS = (ROOT / "mini_app" / "screens" / "dashboard.js").read_text("utf-8")


def test_числа_берутся_из_того_же_среза_что_и_сводка():
    assert "from services import fleet_daily" in DASH
    assert "fleet_daily.gather(pool, uid)" in DASH, (
        "второй запрос по тем же таблицам разошёлся бы со сводкой")
    assert "_blk17" in DASH and ("_blk17," in DASH or "_blk17)" in DASH), (
        "блок не включён в сбор — карточки не будет")


def test_зовём_владельца_только_туда_где_он_может_помочь():
    # «Остывают после флуда» пройдёт само, мёртвый статус не чинится вовсе:
    # звать за ними владельца значит звать его зря.
    head = DASH[DASH.index("async def _blk17"):DASH.index("    def _collector():")]
    assert "dead_proxy" in head and "no_proxy" in head
    assert "cooling" not in head and "dead_status" not in head, (
        "позвали владельца чинить то, что он починить не может")
    assert "if not fixable:" in head and "return" in head


def test_карточка_не_падает_молча():
    head = DASH[DASH.index("async def _blk17"):DASH.index("    def _collector():")]
    assert "log.warning" in head, "сломанный блок исчез бы без следа"
    assert 'add("fleet_idle"' in head


def test_кнопка_ведёт_на_экран_флота():
    assert '"screen": "fleet"' in DASH
    assert "fleet: () => (typeof openHealth === 'function') && openHealth()" in JS, (
        "кнопка без обработчика — мёртвая кнопка")
