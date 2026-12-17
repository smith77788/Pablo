"""Текст читается на той подложке, на которой он реально стоит, в ОБЕИХ темах.

Плашка статуса — это надпись цвета `--green` на подложке `--bg-green-16`, и та
же подложка бывает постелена ещё раз у подкрашенной строки, внутри которой
плашка стоит. Цвет, подобранный по белой карточке, на такой подложке садится:
зелёный #3f9a32 давал на ней 2,84:1, и «🟢 Активен» не читалось.

Пары «фон + текст» берутся из самого CSS, а не из списка цветов: список ровно
там и устаревает, где перестают смотреть. Порог тот же, что у обхода
(deploy/scripts/render_miniapp.mjs, MINIAPP_CONTRAST): ниже 3:1 — нечитаемо.

Обе темы обязательны: цвет, выбранный под тёмный фон, на светлой теме почти
исчезает, и наоборот, а одна проверенная тема выглядит как проверенные обе.
"""
import re
from pathlib import Path

import pytest

INDEX = Path(__file__).resolve().parent.parent / "mini_app" / "index.html"
BAR = 3.0


def _srgb(x: float) -> float:
    x /= 255.0
    return x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4


def _lum(c):
    return 0.2126 * _srgb(c[0]) + 0.7152 * _srgb(c[1]) + 0.0722 * _srgb(c[2])


def _contrast(a, b):
    la, lb = _lum(a), _lum(b)
    return (max(la, lb) + 0.05) / (min(la, lb) + 0.05)


def _over(top, alpha, bottom):
    return tuple(top[i] * alpha + bottom[i] * (1 - alpha) for i in range(3))


def _styles() -> str:
    src = INDEX.read_text(encoding="utf-8")
    css = "".join(re.findall(r"<style[^>]*>(.*?)</style>", src, re.S))
    return re.sub(r"/\*.*?\*/", "", css, flags=re.S)


def _vars(css: str, selector: str):
    i = css.index(selector)
    body = css[i:css.index("}", i)]
    return dict(re.findall(r"--([a-z0-9-]+)\s*:\s*([^;}]+)", body))


def _resolve(value: str, table, depth: int = 0):
    """#rrggbb / rgb(a)(…) / var(--x) → (r, g, b, a); иначе None."""
    value = value.strip()
    if depth > 6:
        return None
    m = re.fullmatch(r"var\(--([a-z0-9-]+)\)", value)
    if m:
        return _resolve(table.get(m.group(1), ""), table, depth + 1)
    m = re.fullmatch(r"#([0-9a-fA-F]{6})", value)
    if m:
        h = m.group(1)
        return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16), 1.0)
    m = re.fullmatch(r"rgba?\(\s*([^)]+)\)", value)
    if m:
        parts = [p.strip() for p in m.group(1).split(",")]
        if parts and parts[0].startswith("var("):
            inner = _resolve(parts[0], table, depth + 1)
            if not inner:
                return None
            alpha = float(parts[1]) if len(parts) > 1 else 1.0
            return (inner[0], inner[1], inner[2], alpha)
        try:
            nums = [float(p) for p in parts]
        except ValueError:
            return None
        if len(nums) == 3:
            return (nums[0], nums[1], nums[2], 1.0)
        if len(nums) == 4:
            return tuple(nums)
    return None


def _table(css: str, theme: str):
    base = _vars(css, ":root{")
    return base if theme == "dark" else {**base, **_vars(css, ':root[data-theme="light"]{')}


def _pairs(theme: str):
    """[(селектор, цвет текста, цвет фона)] — правила, задающие оба цвета."""
    css = _styles()
    table = _table(css, theme)
    out = []
    for sel, body in re.findall(r"([^{}]+)\{([^{}]+)\}", css):
        fg = re.search(r"(?<![-\w])color\s*:\s*([^;!]+)", body)
        bg = re.search(r"background(?:-color)?\s*:\s*([^;!]+)", body)
        if not fg or not bg:
            continue
        f = _resolve(fg.group(1), table)
        b = _resolve(bg.group(1).split(" ")[0], table)
        if f and b:
            out.append((sel.strip(), f, b))
    return out


def _worst(fg, bg, card=(255, 255, 255)):
    """Хуже всего надписи там, где подложка легла дважды: под плашкой в
    подкрашенной строке лежит тот же полупрозрачный цвет."""
    once = _over(bg[:3], bg[3], card)
    twice = _over(bg[:3], bg[3], once) if bg[3] < 1 else once
    return min(_contrast(fg[:3], once), _contrast(fg[:3], twice))


@pytest.mark.parametrize("theme", ["dark", "light"])
def test_the_pairs_are_actually_found(theme):
    """Пустая мерка не даёт находок, и это неотличимо от «проверено и чисто»."""
    pairs = _pairs(theme)
    assert len(pairs) >= 50, len(pairs)
    sels = {s for s, _, _ in pairs}
    for need in (".b-gr", ".b-or", ".b-gy", ".btn-p"):
        assert need in sels, (need, sorted(sels)[:20])


@pytest.mark.parametrize("theme", ["dark", "light"])
def test_text_reads_on_the_background_it_stands_on(theme):
    css = _styles()
    card = _resolve(_table(css, theme)["bg2"], _table(css, theme))
    bad = []
    for sel, fg, bg in _pairs(theme):
        k = _worst(fg, bg, card[:3])
        if k < BAR:
            bad.append(f"{sel}: {k:.2f}:1 (нужно {BAR}:1)")
    assert not bad, f"Нечитаемый текст темы {theme}:\n" + "\n".join(sorted(set(bad)))


def test_the_check_can_actually_fail():
    """Прежний зелёный мерка обязана ловить, нынешний — пропускать."""
    tint = (91.0, 179.0, 75.0, 0.12)
    was = (0x3F, 0x9A, 0x32, 1.0)
    assert _worst(was, tint) < BAR, _worst(was, tint)
    css = _styles()
    now = _resolve(_vars(css, ':root[data-theme="light"]{')["green"], {})
    assert now[:3] != was[:3]
    assert _worst(now, tint) >= BAR, _worst(now, tint)
    # И в тёмной теме: сиреневый #b16de8 на своём оттенке давал 2,75:1.
    dark_tint = (192.0, 132.0, 252.0, 0.15)
    dark_card = _resolve(_vars(css, ":root{")["bg2"], _vars(css, ":root{"))
    assert _worst((0xB1, 0x6D, 0xE8, 1.0), dark_tint, dark_card[:3]) < BAR
    dark_now = _resolve(_vars(css, ":root{")["purple"], _vars(css, ":root{"))
    assert _worst(dark_now, dark_tint, dark_card[:3]) >= BAR
