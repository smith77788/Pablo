"""The queue count still clamps to its current total, never a planned percent."""
from __future__ import annotations

from tests.miniapp_source import js_function


def test_list_and_detail_do_not_fill_live_bar_before_confirmation():
    # The list bar mirrors the queue counter; the detail bar can use journal counts.
    assert "Math.min(99,Math.round((o.done_items||0)/o.total_items*100))" in js_function("renderOps")
    detail = js_function("_opDetLiveHtml")
    assert "Math.min(99, Math.round(doneN / total * 100))" in detail
    assert "t ? '' : ' data-op-bar=" in detail, "SSE очереди не должен менять шкалу журнала целей"


def test_clamped_queue_count_retains_live_anchor_without_plan_percentage():
    rows, detail = js_function("renderOps"), js_function("openOpDetail")
    assert all("Math.min(o.done_items||0,o.total_items)" in code for code in (rows, detail))
    assert "num(dDone)+'/'+num(o.total_items)" in rows
    assert "num(dDone)+' / '+num(o.total_items)" in detail
    assert 'data-op-cnt="${o.id}"' in detail
    assert "data-op-pct=" not in detail
