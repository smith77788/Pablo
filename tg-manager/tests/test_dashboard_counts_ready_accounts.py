"""Плитка «Аккаунты в строю» считает тех же, кого открывает по нажатию.

Дашборд считал «в строю» по одному is_active, а срез «Активные» списка
аккаунтов — по ACTIVE_ACC_SQL (не мёртвый, с сессией, не на остывании). На
флоте с забаненным и истёкшим аккаунтом плитка писала «8 / 8» рядом с
«Забанены 1», а по нажатию открывала пять аккаунтов.
"""
from services import analytics_dashboard, mini_app_api


def test_dashboard_ready_condition_is_the_list_condition():
    assert analytics_dashboard._READY_ACC_SQL == mini_app_api.ACTIVE_ACC_SQL


def test_dashboard_counts_ready_not_just_enabled():
    import inspect
    src = inspect.getsource(analytics_dashboard.get_dashboard_stats)
    assert "FILTER (WHERE is_active = TRUE) AS active" not in src
    assert "_READY_ACC_SQL" in src
