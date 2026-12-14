"""EVA-тема не имеет права резать зоны нажатия ниже 30px.

check_tap_targets.mjs меряет живой layout: min-height:26/30 в theme_eva
давал 29.x px (округление в отчёте = 30) и падал live-тест.
"""
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
THEME = ROOT / "mini_app" / "theme_eva.css"


def test_eva_theme_keeps_tap_targets_at_least_32px():
    src = THEME.read_text("utf-8")
    for sel in (".chip", ".lf-chip", ".btn-mini", ".row-ico", ".chk-row", ".seg-opt"):
        for m in re.finditer(re.escape(sel) + r"\{[^}]+\}", src):
            block = m.group(0)
            hm = re.search(r"min-height:\s*(\d+)px", block)
            wm = re.search(r"(?:^|[;\s{])width:\s*(\d+)px", block)
            hm2 = re.search(r"(?:^|[;\s{])height:\s*(\d+)px", block)
            for label, val in (("min-height", hm), ("width", wm), ("height", hm2)):
                if val and int(val.group(1)) < 30:
                    raise AssertionError(
                        f"EVA {sel} {label}={val.group(1)}px < 30: {block}")
