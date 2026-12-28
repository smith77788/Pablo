"""Доска сделок: под отбором сверху честная строка про то, что показано.

Поиск теперь спрашивает сервер и идёт по всей базе
(tests/test_the_board_search_asks_the_base.py), но колонка по-прежнему
показывает первую страницу НАЙДЕННЫХ. Пока есть неподгруженные карточки
(has_more / deals_has_more), строка зовёт догрузить остальных — и больше не
оправдывается за поиск по загруженному, потому что этого больше нет.
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DB = (ROOT / "mini_app/screens/deals_board.js").read_text(encoding="utf-8")


def _fn(name):
    m = re.search(r"\n(?:async )?function " + name + r"\([\s\S]*?\n}\n", DB)
    assert m, name
    return m.group(0)


def test_render_computes_unloaded_flag_and_note():
    body = _fn("_dkRender")
    # флаг «есть неподгруженные карточки» по обоим видам
    assert "has_more" in body and "deals_has_more" in body
    assert "anyMore" in body
    # подсказка показывается только при активном фильтре и наличии ещё карточек
    assert "_dkFiltering() && anyMore" in body


def test_note_tells_truth_and_points_to_load_more():
    body = _fn("_dkRender")
    assert "Поиск при этом идёт по всей базе" in body
    assert "Показана первая страница каждой колонки" in body
    assert "Показать ещё" in body
    assert "Поиск идёт по загруженным карточкам" not in body, \
        "старая оговорка стала неправдой: ищет сервер"


def test_note_is_prepended_to_board():
    body = _fn("_dkRender")
    assert "staleNote + searchNote + '<div class=\"dk-board\">'" in body
