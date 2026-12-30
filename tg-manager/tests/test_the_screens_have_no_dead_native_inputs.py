"""Ни один экран не спрашивает ввод нативным prompt/confirm/alert.

НАХОДКА. Внутри Telegram WebView нативных `prompt()`, `confirm()` и
`alert()` может не быть вовсе: вызов возвращает null (или ничего не
показывает), и кнопка молча не срабатывает — ровно тот «мёртвый элемент»,
который запрещён замыслом 8. Продукт давно знает об этом (см.
tests/test_ecosystem_dna_has_a_door_in_the_app.py) и держит свои модалки
`askPrompt` / `askConfirm`, но в `screens/community_builder.js` оставалось
девять нативных `prompt()`: название шаблона, время публикации, причина
отказа модерации, пояснение по спору, доказательство вехи, причина отзыва
подтверждения, подтверждение сущности графа, причина знакомства и итог
знакомства. На телефоне владельца все девять вводов были немыми.

Сторож ниже держит все экраны разом, иначе десятый вернётся правкой, где
нативная строка короче.

Замыслы 3 и 8 docs/INTENT.md.
"""
from __future__ import annotations

import re

from pathlib import Path

from tests.miniapp_source import screen_files

_ROOT = Path(__file__).resolve().parents[1] / "mini_app"

# «prompt(» без префикса ask/_; то же для confirm и alert.
_NATIVE = re.compile(r"(?<![\w.$])(prompt|confirm|alert)\s*\(")
_OWN = ("askPrompt", "askConfirm", "askChoice")


def _code(text: str) -> str:
    """Текст без строчных комментариев: пояснение — не вызов."""
    return "\n".join(
        ln for ln in text.splitlines() if not ln.lstrip().startswith("//"))


def _front_files() -> list[Path]:
    """Весь фронт, а не только нарезанные экраны: немой ввод одинаково мёртв
    и в `mini_app/*.js` (подборщики, карты), и в `index.html`."""
    seen = {p.resolve() for p in screen_files()}
    out = list(screen_files())
    for p in sorted(_ROOT.rglob("*.js")):
        if p.resolve() not in seen:
            out.append(p)
    out.append(_ROOT / "index.html")
    return out


def test_ни_один_экран_не_зовёт_нативный_ввод() -> None:
    bad: list[str] = []
    for path in _front_files():
        src = _code(path.read_text("utf-8"))
        for m in _NATIVE.finditer(src):
            before = src[max(0, m.start() - 12):m.start()]
            # Объявление одноимённой функции набора (UI.alert — карточка
            # предупреждения, а не нативное окно) вызовом не является.
            if before.rstrip().endswith("function"):
                continue
            # Своей сборки карточки с именем браузерного окна быть не должно:
            # `const alert = (txt, …) =>` в mini_app/shop_network.js заставлял
            # читателя гадать, окно это или разметка. Переименовано в uiAlert.
            line = src[:m.start()].count("\n") + 1
            bad.append(f"{path.name}:{line} — {m.group(0)}")
    assert not bad, (
        "нативный prompt/confirm/alert в экране: внутри Telegram WebView он "
        "может не показаться вовсе, и ввод будет немым. Берите askPrompt / "
        "askConfirm.\n  " + "\n  ".join(bad))


def test_своя_разметка_не_носит_имя_браузерного_окна() -> None:
    src = (_ROOT / "shop_network.js").read_text("utf-8")
    assert "const uiAlert = (txt" in src
    assert "const alert = (" not in src


def test_подборщик_гео_сети_спрашивает_своей_модалкой() -> None:
    """Кнопка «Сохранить» в подборе каналов молча не срабатывала: нативный
    confirm() возвращал undefined, и сохранение прерывалось на первой строке."""
    src = (_ROOT / "geo_existing_picker.js").read_text("utf-8")
    assert "await askConfirm(" in src
    assert "await confirm(" not in src


def test_замена_сохранила_значения_по_умолчанию() -> None:
    """У двух вводов подставлялось значение — оно не должно было пропасть."""
    src = next(p for p in screen_files()
               if p.name == "community_builder.js").read_text("utf-8")
    assert "{value: CB.com.title + ' — шаблон'}" in src
    assert "value: `${m.seeker || 'Участник'} ищет" in src


def test_отмена_по_прежнему_отличается_от_пустой_строки() -> None:
    """`null` (отменил) и '' (оставил пустым) значат разное — и там, и там."""
    src = next(p for p in screen_files()
               if p.name == "community_builder.js").read_text("utf-8")
    assert "if (r !== null) _cbListingDecision(id, 'reject', r);" in src
    assert "if (note === null) return;" in src


def test_длинные_пояснения_вводятся_многострочно() -> None:
    src = next(p for p in screen_files()
               if p.name == "community_builder.js").read_text("utf-8")
    assert src.count("multiline: true") >= 7, (
        "причина, пояснение и доказательство — это текст в несколько строк")
