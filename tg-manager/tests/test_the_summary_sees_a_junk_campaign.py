"""«Итоги» говорят, когда кампания приводит мусор.

Доля мусорных заявок видна в воронке денег, но туда заходят раз в неделю, а
деньги за рекламу уходят каждый день. Числа берутся ТЕМ ЖЕ срезом, что и
воронка: два места не имеют права ответить разными числами.
"""
from __future__ import annotations

from pathlib import Path

from services import junk_filter as jf

ROOT = Path(__file__).resolve().parents[1]
DASH = (ROOT / "services" / "mini_app_dashboard.py").read_text("utf-8")
JS = (ROOT / "mini_app" / "screens" / "dashboard.js").read_text("utf-8")


def _blk18() -> str:
    """Тело блока из исходника: собирать весь дашборд ради него дорого."""
    i = DASH.index("async def _blk18(")
    return DASH[i:DASH.index("def _collector()")]


def test_блок_подключён_и_его_сбой_не_ломает_итоги():
    assert "_blk18," in DASH or "_blk18)" in DASH, "блок обязан стоять в списке"
    body = _blk18()
    assert "log.warning" in body, "упавший блок не должен уносить все итоги"
    assert "junk_filter.by_campaign(pool, uid)" in body, (
        "числа берём тем же срезом, что и воронка денег")


def test_отбор_и_порядок_живут_в_сервисе():
    rows = [
        {"link_name": "Честная", "named": True, "total": 100, "junk": 3, "share": 3},
        {"link_name": "Блогер", "named": True, "total": 100, "junk": 80, "share": 80},
        {"link_name": "без ссылки", "named": False, "total": 100, "junk": 90, "share": 90},
        {"link_name": "Тонкая", "named": True, "total": 5, "junk": 5, "share": None},
        {"link_name": "Ровно половина", "named": True, "total": 40, "junk": 20, "share": 50},
    ]
    got = jf.alarming(rows)
    assert [c["link_name"] for c in got] == ["Блогер", "Ровно половина"], (
        "прямые заходы — не кампания, а доли, которой нет, тревогой не станет")
    assert jf.alarming([]) == [] and jf.alarming(None) == []


def test_порядок_худшая_первой_и_при_равенстве_крупнее():
    rows = [
        {"link_name": "Мелкая", "named": True, "total": 30, "junk": 24, "share": 80},
        {"link_name": "Крупная", "named": True, "total": 300, "junk": 240, "share": 80},
        {"link_name": "Хуже всех", "named": True, "total": 50, "junk": 45, "share": 90},
    ]
    assert [c["link_name"] for c in jf.alarming(rows)] == [
        "Хуже всех", "Крупная", "Мелкая"], (
        "сверху худшая, при равной доле — та, что крупнее по заявкам")


def test_блок_опирается_на_сервис_а_не_считает_проценты_сам():
    body = _blk18()
    assert "junk_filter.alarming(" in body
    assert "worst = bad[0]" in body, "порядок задан в сервисе и проверен там"
    assert "/ total" not in body and "round(" not in body, (
        "доли вообще нет, пока заявок мало, и решает это junk_filter.share")


def test_худшая_названа_и_остальные_сосчитаны():
    body = _blk18()
    assert "len(bad) - 1" in body, "одна карточка, а не по карточке на кампанию"
    assert '"screen": "money_funnel"' in body, "карточка обязана вести к делу"
    assert '"high" if worst["share"] >= 75' in body
    assert "приметами накрутки" in body, "владелец должен знать, что за приметы"


def test_экран_умеет_открыть_воронку_денег():
    assert "money_funnel: () =>" in JS and "openMoneyFunnel()" in JS
    # Деньги за рекламу — беда денежная, а не техническая.
    assert "'junk_campaign']" in JS
