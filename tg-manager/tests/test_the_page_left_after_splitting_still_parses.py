"""После разрезки в странице не должно оставаться осиротевших слов.

Ленивая сборка (services/miniapp_lazy) выносит функции экрана в отдельный
кусок, а всё прочее оставляет в первой странице. `async` она считает частью
функции, только когда `function` стоит с ним НА ОДНОЙ СТРОКЕ. Стоит слову
оторваться — и в странице остаётся «async» сам по себе. Разбирается это как
обычное выражение, поэтому ни `node --check`, ни прогон экранов не скажут ни
слова, а в браузере страница падает целиком: вместо приложения владелец
видит «Приложение не смогло запуститься. Uncaught ReferenceError: async is
not defined».

Ровно так и вышло в этой правке: поймали только браузерные проверки DOM, и
то по перекрытому «fatal-boot». Поэтому проверка стоит здесь, рядом с
разрезкой, и смотрит на остаток КАЖДОГО экрана.
"""
import pathlib

from services import miniapp_lazy

ROOT = pathlib.Path(__file__).resolve().parents[1]
SCREENS = sorted((ROOT / "mini_app" / "screens").glob("*.js"))
# Слова, которые в странице сами по себе значить ничего не могут: они бывают
# только приставкой к тому, что разрезка унесла с собой.
# «else», «return» и прочее в остатке законны: это верхнеуровневый код
# экрана, который разрезка не трогает. А вот эти два сами по себе значить
# ничего не могут — они бывают только приставкой к унесённой функции.
ORPHANS = ("async", "function")


def _orphans(src: str) -> list[str]:
    toks = miniapp_lazy.tokenize(src)
    spans = [(f.start, f.end) for f in miniapp_lazy.top_level_functions(toks)]
    out = []
    for t in toks:
        if (t.kind == "id" and t.val in ORPHANS and t.depth == 0
                and not any(a <= t.start < b for a, b in spans)):
            out.append(src[max(0, t.start - 60):t.end + 40].replace("\n", " ⏎ "))
    return out


def test_экраны_вообще_есть():
    assert len(SCREENS) > 50, "экраны не нашлись — проверка была бы пустой"


def test_в_остатке_нет_осиротевших_слов():
    bad = []
    for path in SCREENS:
        for hit in _orphans(path.read_text(encoding="utf-8")):
            bad.append(f"{path.name}: …{hit}…")
    assert not bad, (
        "после разрезки в странице остаётся слово без своей функции — "
        "страница упадёт целиком, у ВСЕХ владельцев:\n  " + "\n  ".join(bad))


def test_проверка_ловит_именно_такую_поломку():
    # Та самая форма, что уронила страницу: перенос между async и function.
    assert _orphans("async\n// комментарий\nfunction foo() { return 1; }\n")
    # А законная запись претензий не вызывает.
    assert not _orphans("async function foo() { return 1; }\nlet a = 1;\n")
