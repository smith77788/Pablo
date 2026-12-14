"""Одна типографическая шкала в мини-аппе вместо россыпи литералов.

Аудит (14.12.2026, пункт 5): «шрифты от 10 до 15 px вперемешку». Мелкие
размеры (10–15 px) пишутся токенами `var(--fs-*)`, определёнными один раз в
:root index.html; 10 px нет вовсе — на телефоне это нечитаемо. Крупные
размеры (заголовки, значки-эмодзи) остаются литералами: их немного и каждый
— осознанный.
"""
from __future__ import annotations

import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[1]
MINI = ROOT / "mini_app"
FILES = [MINI / "index.html", *sorted((MINI / "screens").glob("*.js"))]


def test_scale_is_defined_once_in_the_page():
    html = (MINI / "index.html").read_text(encoding="utf-8")
    defs = re.findall(r"--fs-(xs|sm|md|base|lg|xl):(\d+)px", html)
    assert dict(defs) == {"xs": "11", "sm": "12", "md": "13", "base": "14", "lg": "15", "xl": "17"}
    assert len(defs) == 6, "шкала определена больше одного раза"


def test_small_sizes_use_the_scale_not_literals():
    bad = []
    for f in FILES:
        for i, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1):
            for m in re.finditer(r"font-size:\s*(1[0-5])px(?![\w.])", line):
                bad.append(f"{f.name}:{i} {m.group(0)}")
    assert not bad, "размер шрифта литералом вместо var(--fs-*):\n" + "\n".join(bad[:20])


def test_every_used_token_exists():
    known = {"xs", "sm", "md", "base", "lg", "xl"}
    used = set()
    for f in FILES:
        used |= set(re.findall(r"var\(--fs-([a-z0-9]+)", f.read_text(encoding="utf-8")))
    assert used and used <= known, used - known
