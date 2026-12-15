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


def test_ui_more_renders_load_more_button_when_page_has_more():
    """Кнопка «Загрузить ещё» обязана быть в UI.more при has_more.

    Browser-прокси-история ждала `button[name=Загрузить ещё]` и падала по
    таймауту — если more() не отдаёт кнопку, догрузка мертва.
    """
    import re as _re
    from pathlib import Path as _P
    src = _P(__file__).resolve().parents[1] / "mini_app" / "screens" / "ui_kit.js"
    body = src.read_text("utf-8")
    more = body.split("function more(", 1)[1].split("\n  function ", 1)[0]
    assert 'Загрузить ещё' in more
    assert 'ui-more-btn' in more
    assert 'hasMore' in more


def test_pin_repaint_queries_are_lazy_quiet():
    """pin/repaint не должен гидратировать lazy через querySelectorAll.

    Селекторы с токенами 'onclick'/'tab'/'nav-item' у ленивого слоя означают
    «наполнить всё» — и тянули /api на закреплении (home_workbench).
    """
    from pathlib import Path as _P
    src = (_P(__file__).resolve().parents[1] / "mini_app" / "index.html").read_text("utf-8")
    for fn in ("markDrawerActive", "renderFrequent", "buildDrawer", "toast", "hideToast"):
        body = src.split("function " + fn, 1)[1].split("\nfunction ", 1)[0]
        assert "__lzQuiet" in body, f"{fn} не обёрнут в __lzQuiet"
    ux = (_P(__file__).resolve().parents[1] / "mini_app" / "screens" / "ux_kit.js").read_text("utf-8")
    import re as _re
    for fn in ("uxNavPin", "uxNavSave", "uxPinnedHome", "uxResumeHome"):
        m = _re.search(r"function " + fn + r"\(", ux)
        assert m, fn
        body = ux[m.start():].split("\nfunction ", 1)[0]
        assert "__lzQuiet" in body, f"{fn} не обёрнут в __lzQuiet"


def test_proxy_history_uses_one_door_ui_more():
    """История прокси идёт через UI.more (one-door paging), не своей кнопкой."""
    from pathlib import Path as _P
    src = (_P(__file__).resolve().parents[1] / "mini_app" / "screens" / "proxy_history.js").read_text("utf-8")
    assert "UI.more" in src and "fn: 'pxhMore'" in src
    assert 'id="pxhMore"' not in src
