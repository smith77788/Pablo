"""Одно имя на модуль экрана: переменная не должна затирать функцию.

Экран «Входящие» падал у каждого владельца, у кого хоть кто-то ждёт ответа:
метку «ждёт дольше суток» рисовала функция `_ibOverday(at)`, а чип отбора
«🔥 Дольше суток» завёл в том же файле `var _ibOverday = false`. Присваивание
на загрузке затирало поднятую функцию, и первая же строка со словом «ждёт»
ловила `TypeError: _ibOverday is not a function`. Список показывал
«Что-то пошло не так» целиком — не сломанную метку, а пустой ящик.

Ошибка молчит: оба объявления законны по отдельности, `node --check` их
пропускает, а ни один экранный тест разметки не исполняет модуль. Поэтому
проверка общая: в одном файле имя принадлежит либо функции, либо переменной.
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "mini_app"

# Только объявления С НАЧАЛА СТРОКИ: вложенные `const dt = …` внутри функции
# живут в своей области видимости и ничего не затирают.
FUNC_RE = re.compile(r"^(?:async\s+)?function\s+([A-Za-z_$][\w$]*)", re.M)
VAR_RE = re.compile(r"^(?:var|let|const)\s+([A-Za-z_$][\w$]*)", re.M)


def _files() -> list[Path]:
    return sorted(p for p in ROOT.rglob("*.js") if p.is_file())


def test_files_are_found() -> None:
    """Пустой обход молчал бы «нарушений нет» при любом коде."""
    files = _files()
    assert len(files) > 20, [str(p) for p in files]
    assert any(p.name == "crm_inbox.js" for p in files)


def test_no_top_level_variable_shadows_a_function() -> None:
    hits = []
    for path in _files():
        src = path.read_text(encoding="utf-8")
        clash = sorted(set(FUNC_RE.findall(src)) & set(VAR_RE.findall(src)))
        if clash:
            hits.append(f"{path.relative_to(ROOT)}: {', '.join(clash)}")
    assert not hits, (
        "Переменная верхнего уровня носит имя функции того же файла — "
        "на загрузке функция будет затёрта, и вызов упадёт: " + "; ".join(hits)
    )


def test_the_inbox_badge_function_survives() -> None:
    """Та самая строка: метка «горит» зовёт функцию, а не отбор."""
    src = (ROOT / "screens" / "crm_inbox.js").read_text(encoding="utf-8")
    assert re.search(r"^function _ibOverday\(at\)", src, re.M), src[:200]
    assert not re.search(r"^(?:var|let|const) _ibOverday\b", src, re.M)
    assert "_ibOverday(t.last_at)" in src
    # Отбор остался на месте под своим именем — иначе чип «Дольше суток» нем.
    assert re.search(r"^var _ibOverdayOnly = false;", src, re.M)
    assert "'&overday=1'" in src
