"""Списки сообщества не обрываются молча.

РАЗРЫВ. Три списка Community Builder выбирались с постоянным пределом и БЕЗ
итога: база знаний — первые 300 статей, мероприятия и опросы — первые 200,
каталог компаний — первые 300. Ни сервер, ни экран не говорили, что строк
больше: «показано 300» и «всего 300» на экране выглядят одинаково. Владелец
считал обрезок полным списком — ровно тот обман, который уже закрыт для
списков мини-аппа (tests/test_no_silently_cut_lists.py), но жил этажом ниже, в
services/community_society.py.

Замыслы 1, 8 и 12 docs/INTENT.md.
"""
from __future__ import annotations

import inspect
from pathlib import Path

from services import community_society as soc
from tests.miniapp_source import api_function

ROOT = Path(__file__).resolve().parents[1]
_LISTS = ("list_companies", "kb_list", "event_list")


def test_postoyannyi_predel_ushel_iz_vsekh_trekh():
    for name in _LISTS:
        src = inspect.getsource(getattr(soc, name))
        assert "LIMIT 300" not in src and "LIMIT 200" not in src, (
            f"{name} снова обрывает список молча")
        assert "LIMIT $" in src, f"{name} обязан брать предел параметром"
        assert "OFFSET $" in src, f"{name} обязан уметь вторую страницу"


def test_kazhdyi_spisok_nazyvaet_svoi_razmer():
    for name in _LISTS:
        src = inspect.getsource(getattr(soc, name))
        assert "count(*)" in src, f"{name} отдаёт строки без итога"
        assert '"total": total' in src, f"{name} не кладёт итог в ответ"


def test_granitsy_stranitsy_v_odnom_meste():
    assert soc.MAX_PAGE == 200
    assert soc._page(0, -5) == (50, 0), "пустой и отрицательный ввод не ломают список"
    assert soc._page(10_000, 7) == (200, 7), "предел страницы не обходится"
    for name in _LISTS:
        assert "_page(limit, offset)" in inspect.getsource(getattr(soc, name))


def test_ruchki_otdayut_stranitsu_s_itogom():
    for handler in ("cb_companies", "cb_kb", "cb_events"):
        fn = api_function(handler)
        assert "_list_limit(request, 50, 200)" in fn, handler
        assert "_list_offset(request)" in fn, handler
        assert "_page_meta(" in fn, f"{handler} отдаёт страницу без признака обрезки"


def test_ekran_prosit_rovno_pokazannoe_i_umeet_dochitat():
    js = (ROOT / "mini_app" / "screens" / "community_builder.js").read_text("utf-8")
    for path, fn in (("/kb?limit=", "cbKbMore"),
                     ("/events?limit=", "cbEventsMore"),
                     ("/companies?limit=", "cbCompaniesMore")):
        assert path in js, f"экран снова просит список без предела: {path}"
        assert f"fn: '{fn}'" in js, f"{fn} — догрузка должна быть у каждого списка"
    assert "if (key === 'coShown') cbPaneMembers(); else cbRefreshPane();" in js, (
        "компании живут на панели участников: обновлять надо ту панель, "
        "где список и стоит, иначе кнопка «ещё» не делает ничего")


def test_predel_ekrana_ne_vyshe_servernogo():
    js = (ROOT / "mini_app" / "screens" / "community_builder.js").read_text("utf-8")
    i = js.index("function _cbShown(key)")
    assert "Math.min(Number(CB[key]) || 50, 200)" in js[i:i + 300], (
        "экран не должен просить больше, чем отдаёт сервер")
