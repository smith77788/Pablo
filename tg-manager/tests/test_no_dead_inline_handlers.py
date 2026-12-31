"""Мёртвая кнопка: в `onclick` названа функция, которой нет нигде.

Вёрстка цела, текст на экране правильный, кнопка выглядит обычной — а нажатие
не делает ничего, кроме строчки «foo is not defined» в консоли, которую
владелец не открывает. Ни одна мерка обхода такого не видела: обход смотрит
ширину, текст и действия, но не спрашивает, существует ли обработчик.

Обходная мерка (`DEAD_HANDLERS` в deploy/scripts/render_miniapp.mjs) проверяет
то, что ОТРИСОВАНО, — то есть экран в том состоянии, до которого обход дошёл.
Эта проверка дополняет её со стороны исходника: она видит и те кнопки, которые
рисуются только в ветках, куда обход не заходит (пустые состояния, ошибки,
редкие режимы). Поэтому они обе нужны, и ни одна не заменяет другую.

Имя берётся ТОЛЬКО там, где перед ним нет точки: `UI.call(...)` — свойство
объекта, его существование так не проверить.
"""
from __future__ import annotations

import functools
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APP = ROOT / "mini_app"

# Встроенное в язык и в браузер — не повод искать определение в приложении.
# import(...) — загрузка модуля по требованию, тоже часть языка.
_BUILTIN = set(
    """if for while switch catch return typeof function new delete void await in of
    else do try throw case this Number String Boolean Array Object JSON Math Date
    RegExp Promise Set Map parseInt parseFloat encodeURIComponent decodeURIComponent
    isNaN alert confirm prompt event setTimeout clearTimeout setInterval fetch
    requestAnimationFrame structuredClone import""".split()
)

_HANDLER = re.compile(r'on(?:click|change|input|submit|keydown)\s*=\s*(["\'])([\s\S]{0,400}?)\1')
_CALL = re.compile(r"""(^|[^.\w$'"`])([A-Za-z_$][\w$]*)\s*\(""")


def _sources() -> dict[str, str]:
    files = [APP / "index.html"]
    files += sorted((APP / "screens").glob("*.js"))
    files += sorted(APP.glob("*.js"))
    return {f.name: f.read_text(encoding="utf-8") for f in files}


@functools.lru_cache(maxsize=1)
def _defined() -> frozenset[str]:
    """Имена, которые приложение где-нибудь объявляет.

    Областей видимости здесь нарочно НЕ разбираем: классические скрипты делят
    одну глобальную область, а разбор «кто кому виден» дал бы ложные находки на
    совершенно живых кнопках. Задача проверки — поймать имя, которого нет
    ВООБЩЕ НИГДЕ; это и есть мёртвая кнопка.
    """
    text = "\n".join(_sources().values())
    names = set(re.findall(r"(?:^|\n)\s*(?:async\s+)?function\s+([A-Za-z_$][\w$]*)\s*\(", text))
    names |= set(re.findall(r"(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s*)?(?:function|\()", text))
    names |= set(re.findall(r"window\.([A-Za-z_$][\w$]*)\s*=", text))
    return frozenset(names)


def _dangling(sources: dict[str, str], defined: frozenset[str]) -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    for name, text in sources.items():
        for m in _HANDLER.finditer(text):
            for call in _CALL.finditer(m.group(2)):
                fn = call.group(2)
                if fn in _BUILTIN or fn in defined:
                    continue
                out.setdefault(fn, set()).add(name)
    return out


def test_every_inline_handler_names_a_function_that_exists():
    bad = _dangling(_sources(), _defined())
    assert not bad, (
        "в разметке названы обработчики, которых нет нигде — кнопка выглядит "
        "обычной, а нажатие не делает ничего: "
        + "; ".join(f"{k}() в {', '.join(sorted(v))}" for k, v in sorted(bad.items())[:10])
    )


def test_the_check_can_actually_fail():
    """Проверка, которая ничего не находит, обязана доказать, что умеет.

    Два направления сразу: заведомо мёртвое имя обязано найтись, заведомо живое
    — нет. Без второго проверка, находящая ВСЁ, тоже была бы «зелёной» на
    синтетике и завалила бы отчёт на настоящем коде.
    """
    sample = {
        "sample.html": (
            '<button onclick="openInbox()">живая</button>'
            '<button onclick="noSuchHandler7(1)">мёртвая</button>'
            '<button onclick="UI.call(\'x\')">свойство объекта</button>'
        )
    }
    found = _dangling(sample, frozenset({"openInbox"}))
    assert "noSuchHandler7" in found, "мёртвая кнопка не находится — проверка слепа"
    assert "openInbox" not in found, "живая кнопка объявлена мёртвой"
    assert "call" not in found and "UI" not in found, (
        "вызов свойства объекта принят за имя функции — на настоящем коде это "
        "дало бы находку на каждой кнопке из ui_kit")
