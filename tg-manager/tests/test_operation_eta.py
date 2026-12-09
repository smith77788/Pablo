"""An attempt timestamp and queue counters cannot support a finish forecast."""
from __future__ import annotations

from tests.miniapp_source import js_function, miniapp_html


def test_live_surfaces_do_not_mix_current_attempt_with_queue_counters():
    html = miniapp_html()
    assert "function _opEta(" not in html and "data-op-eta" not in html
    assert "Время завершения неизвестно" in js_function("renderOps")
    assert "время завершения не подтверждены" in js_function("_opNowLine")
    assert "Это не время завершения" in js_function("_opNowLine")


def test_activity_keeps_counts_without_result_percent_before_confirmation():
    html = js_function("renderOpProgress")
    assert "Итог не подтверждён" in html
    assert "По счётчику:" in html
    assert "Прогресс уточняется" in html
    assert "${pct}%</span>" not in html
