"""Модули главного скрипта (`screens/app_*.js`) подключены так, что старт их не ждёт.

Разбор монолита index.html вынес 1416 функций главного `<script>` в модули
`mini_app/screens/app_*.js`. Это классические скрипты: они делят с главным
одну глобальную область, но ИСПОЛНЯЮТСЯ после него. Значит функция из модуля
доступна обработчикам и экранам, но НЕ коду, который выполняется при загрузке
главного скрипта: такой вызов упал бы с ReferenceError на старте — и
приложение не открылось бы вовсе.

Здесь это проверяется так же, как выбирались функции для выноса: код
верхнего уровня главного скрипта и всё, что он достаёт по цепочке, не
ссылается ни на одну функцию модулей; модули стоят сразу после главного
скрипта и раньше экранов; функции не объявлены дважды.
"""
from __future__ import annotations

import bisect
import os
import re

from services import miniapp_lazy as lz

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
APP = os.path.join(ROOT, "mini_app")
_APP_TAG = re.compile(r'<script src="(screens/app_[A-Za-z0-9_\-]+\.js)"></script>')


def _html() -> str:
    with open(os.path.join(APP, "index.html"), encoding="utf-8") as f:
        return f.read()


def _main(html: str):
    return max(re.finditer(r"<script>(.*?)</script>", html, re.S), key=lambda m: len(m.group(1)))


# Единственное исключение: неизменяемая строка без вызовов/выражений.
_SPINNER_DECL = """const _spinnerHtml = '<div class="spin-wrap"><div class="spin"></div></div>';"""


def _check_module_top_level(rel: str, src: str) -> None:
    toks = lz.tokenize(src)
    spans = [(f.start, f.end) for f in lz.top_level_functions(toks)]
    if rel == "screens/app_shell.js":
        # Только точная единственная декларация сразу за use strict.
        m = re.match(r"'use strict';\s*(" + re.escape(_SPINNER_DECL) + ")", src)
        if m and src.count(_SPINNER_DECL) == 1:
            spans.append(m.span(1))
    spans.sort()
    starts = [a for a, _ in spans]
    for t in toks:
        if t.depth != 0 or (t.kind == "str" and t.val in ("'use strict'", '"use strict"')):
            continue
        if t.kind == "p" and t.val == ";":
            continue
        k = bisect.bisect_right(starts, t.start) - 1
        assert k >= 0 and spans[k][0] <= t.start < spans[k][1], (
            f"{rel}: код вне функции ({t.val!r}) исполнился бы при загрузке модуля")


def _module_functions(html: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for rel in _APP_TAG.findall(html):
        with open(os.path.join(APP, rel), encoding="utf-8") as f:
            src = f.read()
        for fn in lz.top_level_functions(lz.tokenize(src)):
            assert fn.name not in out, f"{fn.name} объявлена в двух модулях"
            out[fn.name] = rel
        _check_module_top_level(rel, src)
    return out


def test_only_exact_side_effect_free_spinner_literal_is_allowed():
    import pytest

    prefix = "'use strict';\n"
    rel = "screens/app_shell.js"
    _check_module_top_level(rel, prefix + _SPINNER_DECL)
    for bad in ("const something = 1;", "const _spinnerHtml = makeHtml();",
                _SPINNER_DECL + "\nstart();", _SPINNER_DECL + "\n" + _SPINNER_DECL):
        with pytest.raises(AssertionError):
            _check_module_top_level(rel, prefix + bad)
    with pytest.raises(AssertionError):
        _check_module_top_level("screens/app_contacts.js", prefix + _SPINNER_DECL)
    assert _APP_TAG.findall(_html())[0] == rel


def test_modules_follow_the_main_script_before_any_screen():
    html = _html()
    tags = list(_APP_TAG.finditer(html))
    assert len(tags) >= 12, "модули главного скрипта не подключены"
    end = _main(html).end()
    between = html[end:tags[0].start()]
    assert between.strip() == "", "между главным скриптом и его модулями что-то вклинилось"
    first_screen = html.find('<script src="screens/', end)
    assert first_screen == tags[0].start(), "экран подключён раньше модулей главного скрипта"
    for a, b in zip(tags, tags[1:]):
        assert html[a.end():b.start()].strip() == "", "модули главного скрипта идут не подряд"


def test_nothing_run_at_load_reaches_a_module_function():
    html = _html()
    mods = _module_functions(html)
    src = _main(html).group(1)
    toks = lz.tokenize(src)
    funcs = lz.top_level_functions(toks)
    spans = sorted((f.start, f.end, f.name) for f in funcs)
    starts = [s for s, _, _ in spans]
    body: dict[str, set[str]] = {f.name: set() for f in funcs}
    top: set[str] = set()
    for t in toks:
        if t.kind != "id":
            continue
        k = bisect.bisect_right(starts, t.start) - 1
        if k >= 0 and spans[k][0] <= t.start < spans[k][1]:
            body[spans[k][2]].add(t.val)
        else:
            top.add(t.val)
    reach = set(top) | (lz.read_boot(APP) & set(body))
    stack = [n for n in reach if n in body]
    while stack:
        for x in body[stack.pop()]:
            if x in body and x not in reach:
                reach.add(x)
                stack.append(x)
    early = sorted((reach | lz.read_boot(APP)) & set(mods))
    assert not early, (
        "код, исполняемый при загрузке главного скрипта (или список старта "
        "lazy_boot.txt), зовёт функции из модулей screens/app_*.js — на старте "
        "их ещё нет. Верните функцию в index.html: "
        + ", ".join(f"{n} ({mods[n]})" for n in early[:10]))


def test_no_function_lives_both_in_the_page_and_in_a_module():
    html = _html()
    mods = _module_functions(html)
    page = {f.name for f in lz.top_level_functions(lz.tokenize(_main(html).group(1)))}
    assert not (page & set(mods)), sorted(page & set(mods))[:10]
