"""The historical dashboard and its controls have one domain-module owner."""
from collections import Counter
from pathlib import Path
import os
import re
import subprocess
import sys

import pytest
from services.miniapp_lazy import tokenize, top_level_functions

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / 'mini_app'
MOVED = {'openDashboard', '_dashMarkChips', 'loadDashboard',
         'loadDashboardSeries', 'dashDrawChart', 'dashSetMetric', 'dashSetDays', 'dashboardMetrics'}


def names(source):
    return Counter(f.name for f in top_level_functions(tokenize(source)))


def test_history_has_one_dashboard_owner():
    html = (APP / 'index.html').read_text()
    inline = Counter()
    for src in re.findall(r'<script>(.*?)</script>', html, re.S):
        inline.update(names(src))
    assert not (MOVED & set(inline)), 'Dashboard remains in the inline monolith'
    assert not (MOVED & set(names((APP / 'screens/app_contact_groups.js').read_text())))
    dashboard = (APP / 'screens/dashboard.js').read_text()
    assert html.count('<script src="screens/dashboard.js"></script>') == 1
    assert all(names(dashboard)[name] == 1 for name in MOVED)
    assert 'function dashboardMetrics()' in dashboard and 'const DASH_METRICS =' not in html


def test_history_is_not_in_eager_bootstrap():
    from services import miniapp_lazy as lz, miniapp_minify as mm
    def read(rel):
        p = APP / rel
        return p.read_text() if p.is_file() else None
    split = lz.split_page(mm.minify_html(read('index.html')), read,
                          lambda src, _lang: mm.strip_js(src), boot=lz.read_boot(str(APP)))
    lazy = Counter(n for chunk in split.chunks for n in chunk.names)
    assert all(lazy[n] == 1 for n in MOVED)


def test_history_full_and_lazy_mobile():
    from tests.browser_env import browser_missing_reason
    reason = browser_missing_reason()
    if reason:
        pytest.skip(reason)
    run = subprocess.run(['node', 'deploy/scripts/check_dashboard_history_module_dom.mjs'],
                         cwd=ROOT, env={**os.environ, 'PYTHON': sys.executable},
                         text=True, capture_output=True, timeout=110, check=False)
    assert run.returncode == 0, run.stdout + run.stderr
    for width in (320, 390):
        for mode in ('lazy', 'full'):
            assert f'OK {mode} {width}' in run.stdout
