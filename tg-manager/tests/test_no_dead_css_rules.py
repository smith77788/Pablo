"""Мёртвые правила CSS качаются вместе с приложением и стоят байтов.

Бюджет всего кода мини-аппа упирался в потолок, и прежде чем двигать цифру,
байты надо искать. Нашлось 28 правил классов, которых нет ни в разметке, ни в
одном `screens/*.js`, ни в коде сервера: остатки экранов, переписанных на
общие компоненты (`bot-card-*`, `dash-card*`, `act-ico-*`, `btn-mini*`,
`err-txt*`, `note-*`, `acc-ava`, `pava-red`, `cap-prem`, `op-live-pct`,
`qa-tile-val`). Замер: 988 597 → 988 142 байта gzip.

Измеритель построен ПО БЛОКАМ `<style>`, а не по «всему до последнего
`</style>`»: первая версия резала документ по последнему закрывающему тегу,
из-за чего разметка главной попала в «стили», и живые классы
(`home-fold-title`, `freq-row`) объявлялись мёртвыми. Пробник ниже держит эту
границу: заведомо живой класс детектором НЕ возвращается.
"""
from __future__ import annotations

import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[1]

# Классы, которые ставит только JS строкой-склейкой или сервер в HTML-ответе.
# Пустой список — значит таких нет; запись сюда обязана объяснять, кто ставит.
ALLOWED: dict[str, str] = {}


def _dead() -> list[str]:
    html = (ROOT / "mini_app" / "index.html").read_text(encoding="utf-8")
    styles = re.findall(r"<style[^>]*>([\s\S]*?)</style>", html)
    assert len(styles) >= 2, "блоки стилей не найдены — измеритель сломан"
    css = "\n".join(styles)
    outside = re.sub(r"<style[^>]*>[\s\S]*?</style>", "", html)
    hay = outside
    for pat in ("*.js", "*.css"):
        for f in (ROOT / "mini_app").rglob(pat):
            hay += f.read_text(encoding="utf-8", errors="replace")
    for pkg in ("services", "bot"):
        for f in (ROOT / pkg).rglob("*.py"):
            hay += f.read_text(encoding="utf-8", errors="replace")
    defined = sorted(set(re.findall(r"\.([a-z][a-z0-9_-]{2,})\s*(?=[,{:.\s>+])", css)))
    return [c for c in defined if c not in hay and c not in ALLOWED]


def test_no_class_is_styled_and_never_used():
    dead = _dead()
    assert not dead, (
        "правила CSS без единого использования качаются вместе с приложением:\n  "
        + "\n  ".join(dead)
        + "\n\nУдалите правило или впишите в ALLOWED с объяснением, кто ставит класс.")


def test_the_measurer_does_not_call_a_live_class_dead():
    """Пробник на заведомо живом примере — обязателен для такого детектора."""
    html = (ROOT / "mini_app" / "index.html").read_text(encoding="utf-8")
    for live in ("home-fold-title", "freq-row", "vfilter", "row-name"):
        assert f'class="{live}"' in html or f"{live}" in html, live
        assert live not in _dead(), f"{live} — живой класс, а детектор счёл его мёртвым"
