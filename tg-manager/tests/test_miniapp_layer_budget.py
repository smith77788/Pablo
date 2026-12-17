"""Бюджет мини-аппа по слоям: каждое правило краснеет на своём нарушении.

Решение владельца 16.12.2026: вместо одного потолка «весь код мини-аппа <
N КБ» — слои (deploy/scripts/miniapp_layer_budget.py). Здесь проверяется, что
бюджет не вакуумный: на заведомо плохом примере каждое правило даёт находку,
на настоящем мини-аппе — ни одной, а записать похудевший index.html можно,
поднять — нельзя.
"""
from __future__ import annotations

from deploy.scripts import miniapp_layer_budget as lb

BUDGET = {"index_html": 1000, "module_headroom": 10, "new_module_max": 300,
          "modules": {"screens/a.js": 200, "screens/b.js": 100}, "total": 1300}
OK = {"index.html": 1000, "screens/a.js": 200, "screens/b.js": 100}


def test_a_budget_in_bounds_is_green():
    assert lb.check(OK, BUDGET) == []


def test_index_may_only_shrink():
    bad = lb.check({**OK, "index.html": 1001}, BUDGET)
    assert len(bad) == 2 and "index.html" in bad[0] and "только худеет" in bad[0]
    assert lb.check({**OK, "index.html": 1001}, BUDGET, index_slack=1) == []


def test_a_module_over_its_ceiling_is_red():
    bad = lb.check({**OK, "screens/b.js": 101}, BUDGET)
    assert any("screens/b.js" in b and "потолка модуля" in b for b in bad)


def test_an_unregistered_module_is_red_and_names_the_fix():
    bad = lb.check({**OK, "screens/c.js": 5}, {**BUDGET, "total": 10**9})
    assert bad and "--add screens/c.js" in bad[0]


def test_a_stale_entry_is_red():
    sizes = {k: v for k, v in OK.items() if k != "screens/b.js"}
    assert any("файла нет" in b for b in lb.check(sizes, BUDGET))


def test_the_sum_has_its_own_ceiling():
    bad = lb.check(OK, {**BUDGET, "total": 1299})
    assert bad == [f"сумма слоёв 1300 Б gzip больше общего потолка 1299 Б"]


def test_shrink_never_raises():
    assert lb.shrink({**OK, "index.html": 900}, BUDGET)["index_html"] == 900
    assert lb.shrink({**OK, "index.html": 1100}, BUDGET)["index_html"] == 1000


def test_a_new_module_has_a_size_limit():
    import pytest

    with pytest.raises(SystemExit):
        lb.add_module("screens/c.js", {**OK, "screens/c.js": 301}, BUDGET)
    out = lb.add_module("screens/c.js", {**OK, "screens/c.js": 50}, BUDGET)
    assert out["modules"]["screens/c.js"] == 60 and "screens/c.js" not in BUDGET["modules"]


def test_the_real_mini_app_fits_its_layers():
    sizes = lb.measure()
    bad = lb.check(sizes, lb.load())
    assert not bad, "\n".join(bad)
    # Модули главного скрипта (разбор монолита) — каждый под потолком нового модуля:
    # монолит не собран обратно в один большой файл.
    app = {k: v for k, v in sizes.items() if k.startswith("screens/app_")}
    assert len(app) >= 12 and max(app.values()) <= lb.load()["new_module_max"], app
