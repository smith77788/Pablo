"""The queue count still clamps to its current total, never a planned percent."""
from __future__ import annotations

from tests.miniapp_source import js_function


def test_list_and_detail_clamp_visual_bar_to_100():
    # The list bar mirrors the queue counter; the detail bar can use journal counts.
    assert "Math.min(100,Math.round((o.done_items||0)/o.total_items*100))" in js_function("renderOps")
    assert "Math.min(100, Math.round(doneN / total * 100))" in js_function("_opDetLiveHtml")


def test_clamped_queue_count_retains_live_anchor_without_plan_percentage():
    rows, detail = js_function("renderOps"), js_function("openOpDetail")
    assert all("Math.min(o.done_items||0,o.total_items)" in code for code in (rows, detail))
    assert "num(dDone)+'/'+num(o.total_items||0)" in rows
    assert "num(dDone)+' / '+num(o.total_items)" in detail
    assert 'data-op-cnt="${o.id}"' in detail
    assert "data-op-pct=" not in detail
