"""Explicit unknown finish state must not hide current evidence or navigation."""
from __future__ import annotations

from tests.miniapp_source import js_function, miniapp_html, screen_files


def test_row_keeps_clock_wait_note_and_links_but_does_not_forecast_finish():
    row = js_function("renderOps")
    assert "К обновлению с создания" in row and "Всего с создания" in row
    assert "Время завершения неизвестно" in row
    assert "!o.active_wait" in row and "waitNote" in row
    assert "openOpDetail" in row


def test_no_dead_twin_of_the_live_code_came_back():
    names = ("deleteCmd", "_opSpeed", "renderLoadMore")
    src = miniapp_html() + "\n".join(p.read_text(encoding="utf-8") for p in screen_files())
    for name in names:
        assert f"function {name}" not in src
