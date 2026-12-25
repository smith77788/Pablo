"""Строка остатка без кнопки — тупик, а не отчёт.

`UI.more` печатает «Показано N из M» и кнопку «Загрузить ещё», но кнопку
только если ей дали `fn`. Без него на экране остаётся честное число и ни
одного способа дойти до остальных строк — хуже молчания: владелец ВИДИТ, что
есть ещё 114 заказов, и не может их открыть.

Так стояли два места: заказы покупателей у поставщика («Показано 20 из 134»)
и список планов Гео-сети, с которого снимают модель проекта (сотня из
скольких угодно).

Законные случаи остаются: ветка «показано всё» (`allLabel`) кнопке не нужна,
а предпросмотр изменений показывает первые полсотни строк НАМЕРЕННО — это
сводка различий, а не список, по которому ходят.
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FILES = sorted((ROOT / "mini_app" / "screens").glob("*.js")) + [
    ROOT / "mini_app" / "index.html"]

# Осознанные исключения: кусок самого вызова → причина. Ключ — не имя файла:
# иначе одно исключение закрывает глаза на все остальные остатки этого экрана,
# а именно так тупик с планами Гео-сети и прятался за сводкой различий.
ALLOWED = {
    "{shown: 50, total: rows.length}":
        "свод различий плана: первые 50 строк — намеренная сводка, не список",
    "{shown: 60, total: rows.length}":
        "исключения сети: весь список уже в памяти, дальше листают прокруткой",
    "{shown: Math.min(60, rows.length), total: rows.length}":
        "каталог пресетов целиком в памяти, сужается поиском по названию",
}


def _calls():
    for path in FILES:
        src = path.read_text(encoding="utf-8")
        for m in re.finditer(r"UI\.more\(\{", src):
            i = m.end() - 1
            depth = 0
            end = i
            for j in range(i, min(len(src), i + 800)):
                if src[j] == "{":
                    depth += 1
                elif src[j] == "}":
                    depth -= 1
                    if depth == 0:
                        end = j
                        break
            yield path.name, src.count("\n", 0, m.start()) + 1, src[i:end + 1]


def _pages_properly(name: str) -> bool:
    """Есть ли в этом файле хоть один остаток С кнопкой."""
    for other, _line, body in _calls():
        if other == name and "fn:" in body:
            return True
    return False


def test_no_remainder_without_a_way_to_load_it():
    dead = []
    for name, line, body in _calls():
        if "fn:" in body:
            continue
        key = " ".join(body.split())
        if any(" ".join(k.split()) == key for k in ALLOWED):
            continue
        # «Показаны все» — это ветка, где остатка нет; она законна только там,
        # где у того же экрана есть и ветка с настоящей кнопкой.
        if "allLabel" in body and _pages_properly(name):
            continue
        dead.append(f"{name}:{line} {body[:90]}")
    assert not dead, (
        "остаток показан, а догрузить его нечем:\n  " + "\n  ".join(dead)
        + "\n\nЛибо дайте UI.more `fn`, либо не печатайте число, которого "
          "нельзя достичь.")


def test_the_allowed_exceptions_are_still_there():
    """Исключение без кода за ним со временем прикрывает чужой тупик."""
    seen = {" ".join(body.split()) for _n, _l, body in _calls()}
    stale = sorted(k for k in ALLOWED if " ".join(k.split()) not in seen)
    assert not stale, f"эти исключения больше не на что ссылаются: {stale}"
