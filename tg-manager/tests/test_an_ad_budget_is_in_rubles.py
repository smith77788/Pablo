"""Бюджет размещения — в рублях, и имя параметра об этом не врёт.

`ad_intelligence.get_recommendations` принимала `budget_stars`, а сравнивала
значение с ценой размещения в РУБЛЯХ (`estimate_ad_price_rub`). Код работал:
бот спрашивает «сумму в рублях» и передаёт её как есть. Врало имя — и это
опаснее кода, потому что следующий, кто подключит рекомендации к мини-аппу,
честно перевёл бы Stars в рубли и сломал бы фильтр молча (цены бы разъехались
в сто раз, а экран остался бы правдоподобным).

Там же вторая половина: выборка читала legacy-колонку `ad_price_est`
(schema_v120, комментарий «in Stars or USD cents»), хотя сканер с
schema_v330 пишет `ad_price_rub`. У свежих строк в них одно и то же значение,
поэтому ошибка была невидимой — ровно тот случай, когда дубль ждёт, пока
колонки разойдутся.
"""
from __future__ import annotations

import inspect
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = (ROOT / "services" / "ad_intelligence.py").read_text(encoding="utf-8")


def test_the_parameter_is_named_in_rubles():
    from services.ad_intelligence import get_recommendations

    names = list(inspect.signature(get_recommendations).parameters)
    assert "budget_rub" in names, names
    assert "budget_stars" not in names, (
        "бюджет снова называется в Stars, а сравнивается с ценой в рублях")


def test_no_caller_passes_stars():
    # Иглу собираем из частей: иначе файл этого теста находил бы сам себя.
    needle = "budget_" + "stars="
    me = Path(__file__).resolve()
    for d in ("services", "bot", "mini_app", "tests"):
        for p in (ROOT / d).rglob("*.py"):
            if p.resolve() == me:
                continue
            if needle in p.read_text(encoding="utf-8"):
                raise AssertionError(f"{p}: передаёт бюджет как Stars")


def test_the_price_comes_from_the_live_column():
    m = re.search(r"async def get_recommendations\(.*?\n(.*?)\nasync def ", SRC,
                  re.DOTALL)
    assert m, "get_recommendations не найдена"
    body = m.group(1)
    # и фильтр, и выбранное значение берут рублёвую колонку с откатом на legacy
    assert body.count("COALESCE(NULLIF(ad_price_rub, 0), ad_price_est)") == 2, (
        "цена снова читается только из legacy ad_price_est")
    # охват — из reach_rate, как на экране сводки
    assert "COALESCE(NULLIF(reach_rate, 0), er_rate)" in body
    assert "owner_id = $1" in body, "скоуп владельца пропал"
