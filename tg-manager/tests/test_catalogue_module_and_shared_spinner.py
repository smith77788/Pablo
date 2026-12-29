"""Keep read-only catalogue rendering modular; reuse the literal shared spinner."""
import os
from collections import Counter
from pathlib import Path
import re
import subprocess
import sys

import pytest

from services import miniapp_lazy as lz, miniapp_minify as mm

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "mini_app"
MOVED = {"_chFiltered", "renderChannels"}
SHARED = (
    "app_bot_people", "presence_avatar", "app_presence", "mailboxes",
    "mp_market", "promises", "resource_activity", "ad_intel",
    "app_mesh_intel", "sales_growth", "integrations", "app_accounts", "geo_os", "infra",
    "dashboard", "ranking_history", "accounts_list", "account_picker",
)
LITERAL = """'<div class="spin-wrap"><div class="spin"></div></div>'"""


def test_catalogue_renderer_has_one_owner_and_is_deferred():
    html = (APP / "index.html").read_text()
    inline = Counter(f.name for text in re.findall(r"<script>(.*?)</script>", html, re.S)
                     for f in lz.top_level_functions(lz.tokenize(text)))
    assert not MOVED.intersection(inline)
    assert html.count('<script src="screens/app_channels.js"></script>') == 1
    source = (APP / "screens/app_channels.js").read_text()
    names = Counter(f.name for f in lz.top_level_functions(lz.tokenize(source)))
    assert all(names[n] == 1 for n in MOVED)

    def read(rel):
        p = APP / rel
        return p.read_text() if p.is_file() else None

    split = lz.split_page(mm.minify_html(html), read, lambda src, _lang: mm.strip_js(src),
                          boot=lz.read_boot(str(APP)))
    lazy = Counter(n for chunk in split.chunks for n in chunk.names)
    assert all(lazy[n] == 1 for n in MOVED)


def test_loading_markup_has_one_shared_literal():
    shell = (APP / "screens/app_shell.js").read_text()
    assert shell.count("const _spinnerHtml = " + LITERAL + ";") == 1
    html = (APP / "index.html").read_text()
    start = html.index('<script src="screens/app_shell.js"></script>')
    for name in SHARED:
        source = (APP / f"screens/{name}.js").read_text()
        assert LITERAL not in source and re.search(r"\b_spinnerHtml\b", source), name
        assert start < html.index(f'<script src="screens/{name}.js"></script>')


def test_catalogue_and_promises_use_real_spinner_full_and_lazy():
    from tests.browser_env import browser_missing_reason
    reason = browser_missing_reason()
    if reason:
        pytest.skip(reason)
    run = subprocess.run(["node", "deploy/scripts/check_catalogue_shared_spinner_dom.mjs"],
                         cwd=ROOT, env={**os.environ, "PYTHON": sys.executable},
                         text=True, capture_output=True, timeout=110, check=False)
    assert run.returncode == 0, run.stdout + run.stderr
    for mode in ("lazy", "full"):
        for width in (320, 390):
            assert f"OK {mode} {width}" in run.stdout
