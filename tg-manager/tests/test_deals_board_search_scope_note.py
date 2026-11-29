"""Доска сделок: поиск (_dkMatch) фильтрует только ЗАГРУЖЕННЫЕ карточки. При
многих сделках нужный клиент может лежать за пределами первой страницы
колонки, и доска показывала «Не подходит под отбор», будто его нет — поиск
выглядел сломанным. Теперь при активном поиске и наличии неподгруженных
карточек (has_more / deals_has_more) сверху честная подсказка: искать глубже
через «Показать ещё». Класс тот же, что «найдено среди загруженных».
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
    assert "загруженным карточкам" in body
    assert "Показать ещё" in body


def test_note_is_prepended_to_board():
    body = _fn("_dkRender")
    assert "searchNote + '<div class=\"dk-board\">'" in body
