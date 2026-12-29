"""Связи между колонками: найти в образце, проверить на новом материале.

«Сумма = цена × количество» — свойство данных, а не оформления: оно переживает
переименование, перестановку и потерю шапки. Поэтому связи служат трижды:
узнать колонку, когда названия не помогают; выбрать прочтение числа; найти
строку, где значение распозналось неверно.
"""
from __future__ import annotations

import random
from decimal import Decimal
from itertools import combinations
from typing import Any, Sequence

MIN_ROWS = 6
MIN_SHARE = .9
SAMPLE = 200
MAX_NUM = 12

Col = Sequence["Decimal | None"]


def dec(v: str | None) -> Decimal | None:
    try:
        return Decimal(v) if v not in (None, "") else None
    except ArithmeticError:
        return None


def close(a: Decimal, b: Decimal) -> bool:
    """Равенство с точностью до округления копеек. У чисел меньше двух копейка —
    уже заметная доля, поэтому допуск там относительный: иначе «сходится» что угодно."""
    size = abs(b)
    return abs(a - b) <= max(size * Decimal("0.0005"), Decimal("0.011") if size >= 2 else size * Decimal("0.005"))


OPS = {"mul": lambda a, b: a * b, "add": lambda a, b: a + b, "off": lambda a, b: a * (100 - b) / 100}
SIGN = {"mul": "{c} = {a} × {b}", "add": "{c} = {a} + {b}", "off": "{c} = {a} − {b} %"}


def _share(op: str, a: Col, b: Col, c: Col) -> tuple[int, int]:
    """(сколько строк сходится, сколько проверено). Строки, где связь
    выполняется сама собой (ноль, единица), ничего не доказывают."""
    ok = n = 0
    f = OPS[op]
    for x, y, z in zip(a, b, c):
        if x is None or y is None or z is None:
            continue
        if x == 0 or y == 0 or (op == "mul" and (x == 1 or y == 1)):
            continue
        want = f(x, y)
        # Прибавили почти ноль — «c = a» верно и без связи; такая строка тоже молчит.
        if abs(want - x) <= abs(want) / 200 or (op != "off" and abs(want - y) <= abs(want) / 200):
            continue
        n += 1
        ok += close(z, want)
    return ok, n


def _holds(op: str, a: Col, b: Col, c: Col) -> float:
    ok, n = _share(op, a, b, c)
    if n < MIN_ROWS or ok / n < MIN_SHARE:
        return 0.0
    # Связь обязана исчезать, если перемешать строки: иначе она держится на
    # одинаковых значениях, а не на зависимости колонок.
    mixed = list(c)
    random.Random(7).shuffle(mixed)
    k, m = _share(op, a, b, mixed)
    return ok / n if m and k / m < .5 else 0.0


def mine(cols: dict[str, Col], percent: set[str] | None = None) -> list[dict[str, Any]]:
    """Все связи троек колонок, которые держатся в образце."""
    names = [k for k, v in cols.items() if sum(x is not None for x in v) >= MIN_ROWS][:MAX_NUM]
    cut = {k: list(cols[k])[:SAMPLE] for k in names}
    percent = percent or set()
    out = []
    for a, b in combinations(names, 2):
        for c in names:
            if c in (a, b):
                continue
            for op in ("mul", "add"):
                if s := _holds(op, cut[a], cut[b], cut[c]):
                    out.append({"op": op, "a": a, "b": b, "c": c, "share": round(s, 3)})
            for x, p in ((a, b), (b, a)):
                if p in percent and (s := _holds("off", cut[x], cut[p], cut[c])):
                    out.append({"op": "off", "a": x, "b": p, "c": c, "share": round(s, 3)})
    # Из «c = a + b» с точностью до округления не следует выбрасывать остальные:
    # лишняя связь безвредна, если держится, и только усиливает проверку.
    return out


def text(inv: dict[str, Any], title: dict[str, str]) -> str:
    return SIGN[inv["op"]].format(**{k: "«" + title.get(inv[k], inv[k]) + "»" for k in "abc"})


def expected(inv: dict[str, Any], row: dict[str, Decimal | None], want: str) -> Decimal | None:
    """Каким должно быть значение want, если верны два других."""
    a, b, c = (row.get(inv[k]) for k in "abc")
    try:
        if want == inv["c"]:
            return None if a is None or b is None else OPS[inv["op"]](a, b)
        if c is None:
            return None
        if want == inv["a"]:
            if b is None:
                return None
            return c / b if inv["op"] == "mul" else c - b if inv["op"] == "add" else c * 100 / (100 - b)
        if a is None:
            return None
        return c / a if inv["op"] == "mul" else c - a if inv["op"] == "add" else 100 - c * 100 / a
    except ArithmeticError:
        return None


# Пары цифр и букв, которые путает распознавание и рука.
_LOOK = {frozenset(p) for p in ("08", "06", "17", "38", "35", "56", "89", "49", "27", "14", "3З", "0О", "0O", "1l", "1I", "5S", "8B", "69")}


def misread(a: str, b: str) -> str:
    """Чем могла появиться a вместо b: одна цифра, перестановка, потерянный знак. '' — непохоже."""
    if a == b:
        return ""
    if len(a) == len(b):
        d = [i for i in range(len(a)) if a[i] != b[i]]
        if len(d) == 1:
            pair = frozenset((a[d[0]], b[d[0]]))
            return "похожие знаки «%s» и «%s»" % (b[d[0]], a[d[0]]) if pair in _LOOK else "отличается один знак"
        if len(d) == 2 and d[1] == d[0] + 1 and a[d[0]] == b[d[1]] and a[d[1]] == b[d[0]]:
            return "соседние знаки переставлены"
    elif abs(len(a) - len(b)) == 1:
        s, t = sorted((a, b), key=len)
        if any(t[:i] + t[i + 1:] == s for i in range(len(t))):
            if a.replace(".", "") == b.replace(".", ""):
                return "сдвинут дробный знак"
            return "потерян знак" if len(a) < len(b) else "лишний знак"
    return "сдвинут дробный знак" if "." in a + b and a.replace(".", "") == b.replace(".", "") else ""


def _plain(d: Decimal) -> str:
    s = format(d.quantize(Decimal("0.01")).normalize(), "f")
    return s


def diagnose(invs: list[dict[str, Any]], row: dict[str, Decimal | None]) -> dict[str, Any] | None:
    """Строка, где связь нарушена: какие ячейки под подозрением и чем их можно объяснить.

    Правка предлагается, только если ровно одно изменение ОДНОЙ ячейки
    восстанавливает ВСЕ связи строки и похоже на ошибку чтения. Иначе — честное
    «одно из этих значений неверно»."""
    tested = [i for i in invs if all(row.get(i[k]) is not None for k in "abc")]
    broken = [i for i in tested if not close(row[i["c"]], OPS[i["op"]](row[i["a"]], row[i["b"]]))]
    if not broken:
        return None
    cells = sorted({i[k] for i in broken for k in "abc"})
    fixes = []
    for f in cells:
        want = expected(broken[0], row, f)
        if want is None:
            continue
        q = Decimal(_plain(want))
        how = misread(_plain(row[f]), _plain(q))
        fixed = {**row, f: q}
        if how and all(close(fixed[i["c"]], OPS[i["op"]](fixed[i["a"]], fixed[i["b"]])) for i in tested):
            fixes.append({"field": f, "value": _plain(q), "how": how})
    return {"cells": cells, "broken": broken, "fix": fixes[0] if len(fixes) == 1 else None, "options": len(fixes)}
