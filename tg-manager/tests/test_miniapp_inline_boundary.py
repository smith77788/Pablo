"""Architecture boundary: new feature functions belong to screen modules."""
from collections import Counter
import json
from pathlib import Path

from deploy.scripts.miniapp_inline_guard import inline_function_names as inline_names
from services.miniapp_lazy import tokenize, top_level_functions

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "mini_app"
MOVED = {
    "openRanking", "loadRanking", "renderRankingChecker", "renderRankingList",
    "renderRankingAlerts", "loadRankingSearchEvents", "renderRankingChart",
}


def test_inline_functions_only_leave_the_monolith():
    allowed = Counter(json.loads((ROOT / "deploy/miniapp_inline_functions.json").read_text()))
    actual = inline_names((APP / "index.html").read_text(encoding="utf-8"))
    assert not (actual - allowed), "New inline functions must live in modules: " + str(actual - allowed)
    assert not any(n in actual for n in MOVED)


def test_boundary_detects_new_function_and_duplicate():
    sample = "<script>function original(){} function added(){} function original(){}</script>"
    assert inline_names(sample) - Counter({"original": 1}) == Counter({"added": 1, "original": 1})


def test_boundary_collects_attributed_case_insensitive_scripts_without_data_or_src():
    sample = (
        '<SCRIPT type="text/javascript">async function original(){}</SCRIPT>'
        '<script defer>function* generator(){}</script>'
        '<script type="application/json">{"example":"function notCode(){}"}</script>'
        '<script src="screens/a.js">function ignored(){}</script>'
        '<!-- <script>function comment(){}</script> -->'
    )
    assert inline_names(sample) == Counter({"original": 1, "generator": 1})


def test_ranking_overview_has_one_module_owner():
    html = (APP / "index.html").read_text(encoding="utf-8")
    src = APP / "screens/ranking_history.js"
    assert html.count('<script src="screens/ranking_history.js"></script>') == 1
    assert src.exists()
    names = Counter(f.name for f in top_level_functions(tokenize(src.read_text(encoding="utf-8"))))
    assert MOVED <= set(names)
    assert all(names[n] == 1 for n in MOVED)


def test_ranking_overview_stays_out_of_bootstrap():
    from services import miniapp_lazy as lz, miniapp_minify as mm
    html = mm.minify_html((APP / "index.html").read_text(encoding="utf-8"))

    def read(rel):
        path = APP / rel
        return path.read_text(encoding="utf-8") if path.is_file() else None

    split = lz.split_page(html, read, lambda src, _lang: mm.strip_js(src),
                          boot=lz.read_boot(str(APP)))
    lazy = Counter(n for part in split.chunks for n in part.names)
    assert all(lazy[n] == 1 for n in MOVED), "Overview must stay in deferred chunks"


def test_ranking_module_full_and_lazy_mobile():
    import os
    import subprocess
    import sys
    import pytest
    from tests.browser_env import browser_missing_reason

    reason = browser_missing_reason()
    if reason:
        pytest.skip(reason)
    run = subprocess.run(
        ["node", "deploy/scripts/check_ranking_overview_module_dom.mjs"], cwd=ROOT,
        env={**os.environ, "PYTHON": sys.executable}, text=True,
        capture_output=True, timeout=100, check=False,
    )
    assert run.returncode == 0, run.stdout + run.stderr
    for mode in ("lazy", "full"):
        for width in (320,390):
            assert f"OK {mode} {width}" in run.stdout
