"""Переключатель нажимается пальцем, а не ногтем.

`.toggle` был 42×24 — ниже порога в 30 пикселей, который меряет живая
проверка tests/test_miniapp_tap_targets_live.py. Дорожка переехала в
`::before`, сам элемент стал 42×44, вид прежний. Здесь — дешёвый сторож на
случай, если кто-то вернёт высоту обратно: живая проверка требует Chromium и
в CI пропускается.
"""
from __future__ import annotations

import re
from pathlib import Path

SRC = (Path(__file__).resolve().parents[1] / "mini_app" / "index.html").read_text("utf-8")


def _rule(selector: str) -> str:
    m = re.search(re.escape(selector) + r"\{([^}]*)\}", SRC)
    assert m, selector
    return m.group(1)


def test_the_switch_itself_is_a_finger_tall() -> None:
    body = _rule(".toggle")
    height = re.search(r"height:(\d+)px", body)
    assert height and int(height.group(1)) >= 30, body
    width = re.search(r"width:(\d+)px", body)
    assert width and int(width.group(1)) >= 30, body


def test_the_track_still_looks_like_a_track() -> None:
    track = _rule(".toggle::before")
    assert "border-radius:12px" in track and "height:24px" in track
    assert "background:var(--btn-solid)" in _rule(".toggle.on::before")
