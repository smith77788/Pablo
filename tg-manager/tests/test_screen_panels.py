"""«Мои кнопки» на экранах модулей: каталог, проверка набора, связь с экраном."""
from __future__ import annotations

import pathlib
import re

import pytest
from services import screen_panels as sp
from services.task_sections import SECTIONS

ROOT = pathlib.Path(__file__).resolve().parents[1]
JS = (ROOT / "mini_app" / "screens" / "module_panel.js").read_text(encoding="utf-8")


def test_every_tile_of_the_sections_is_a_transition():
    keys = [t["key"] for t in sp.tiles()]
    assert keys == [t for s in SECTIONS for t in s.tiles]


def test_every_quick_action_has_a_handler_on_the_screen_and_back():
    """Ключ без обработчика — кнопка, которая отвечает «недоступно»."""
    handled = set(re.findall(r"case '([a-z_]+)':", JS))
    assert handled == set(sp.QUICK_ACTIONS)


def test_clean_buttons_keeps_known_and_drops_duplicates():
    tile = sp.tiles()[0]["key"]
    out = sp.clean_buttons([
        {"kind": "tile", "key": tile}, {"kind": "action", "key": "new_deal"},
        {"kind": "flow", "key": "7"}, {"kind": "tile", "key": tile}], {7})
    assert out == [{"kind": "tile", "key": tile}, {"kind": "action", "key": "new_deal"},
                   {"kind": "flow", "key": 7}]


@pytest.mark.parametrize("raw,msg", [
    ("x", "не списком"),
    ([{"kind": "tile", "key": "Нет такого"}], "модуля нет"),
    ([{"kind": "action", "key": "rm_rf"}], "действия нет"),
    ([{"kind": "flow", "key": 8}], "не найдена"),
    ([{"kind": "flow", "key": "x"}], "не найдена"),
    ([{"kind": "js", "key": "alert(1)"}], "вид кнопки"),
    ([{"kind": "action", "key": "new_deal"}] * 2 + [{"kind": "action", "key": k}
                                                     for k in sp.QUICK_ACTIONS] * 2, "не больше"),
])
def test_clean_buttons_refuses_in_russian(raw, msg):
    with pytest.raises(ValueError, match=msg):
        sp.clean_buttons(raw, {7})


def test_screen_ids():
    assert sp.valid_screen("s-crm") and sp.valid_screen("s-uni-dash")
    assert not sp.valid_screen("crm") and not sp.valid_screen("s-<x>") and not sp.valid_screen("s-" + "a" * 50)


def test_every_push_draws_the_screen_buttons():
    page = (ROOT / "mini_app" / "index.html").read_text(encoding="utf-8")
    body = page[page.index("function push(sid) {"):page.index("function back() {")]
    assert "mpOnPush(sid)" in body
