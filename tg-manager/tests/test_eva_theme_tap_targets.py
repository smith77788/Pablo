"""Минимум зоны нажатия — 32px во всех слоях стилей.

check_tap_targets.mjs меряет `getBoundingClientRect().height < 30`. При
min-height:30px субпиксельная вёрстка (deviceScaleFactor=2) даёт 29.x и
live-тест падает: «h=30» в отчёте — это округление 29.5–29.9.
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LAYERS = ("mini_app/density.css", "mini_app/theme_eva.css", "mini_app/index.html")
WATCH = (".chip", ".lf-chip", ".btn-mini", ".row-ico", ".chk-row", ".seg-opt", ".ui-btn")


def test_tap_layers_keep_min_32px():
    offenders: list[str] = []
    for rel in LAYERS:
        src = (ROOT / rel).read_text("utf-8")
        for sel in WATCH:
            # Селектор класса без потомков: `.chip{...}` / `.chip.on{...}`,
            # но не `.chip .ig-btn-ico{width:14px}`.
            for m in re.finditer(
                r"(?:^|[,\s])" + re.escape(sel)
                + r"(?:[.:][\w-]+)*\s*\{([^}]*)\}", src, re.M
            ):
                body = m.group(1)
                for prop in ("min-height", "min-width", "height", "width"):
                    hm = re.search(r"(?:^|[;\s{])" + prop + r":\s*(\d+)px", body)
                    if hm and int(hm.group(1)) < 32:
                        offenders.append(f"{rel} {sel} {prop}={hm.group(1)}px")
    assert not offenders, (
        "зона нажатия ниже 32px (live-мерка даст 29.x и упадёт):\n  "
        + "\n  ".join(offenders)
    )
