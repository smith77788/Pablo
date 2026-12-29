"""Лаборатория: что схема сделает с испорченными копиями вашего материала.

Правильный ответ известен заранее — это значения исходного материала, — поэтому
каждую ячейку испорченной копии можно отнести к одному из трёх исходов:
верно, честно помечено, ТИХАЯ ОШИБКА. Важен третий: он показывает, где схема
соврёт молча. Порчи воспроизводимы (зерно), материал никуда не уходит.
"""
from __future__ import annotations

import copy
import random
from decimal import Decimal
from typing import Any, Callable

from services.doclab import engine as en
from services.doclab import source as src
from services.doclab import structure as st
from services.doclab import values as vl

MAX_ROWS = 60
Rows = list[list[str]]


class Case:
    """Копия таблицы вместе с тем, откуда взялась каждая строка."""

    def __init__(self, names: list[str], rows: Rows, cols: dict[str, int], types: dict[str, str]):
        self.names, self.rows = names[:], [r[:] for r in rows]
        self.origin: list[int | None] = list(range(len(rows)))
        self.cols, self.types = dict(cols), types
        self.above: Rows = []
        self.below: Rows = []
        self.dropped = 0
        self.flip = False
        self.truth: list[dict[str, tuple[str, str]]] = []

    def layer(self) -> src.Layer:
        w = len(self.names)
        rows = [*(r + [""] * (w - len(r)) for r in self.above), self.names, *self.rows, *(r + [""] * (w - len(r)) for r in self.below)]
        if self.flip:
            rows = [list(c) for c in zip(*rows)]
        return {"kind": "text", "grids": [{"name": "Копия", "kind": "table", "rows": rows}], "text": ""}


def _shuffle(c: Case, rnd: random.Random) -> None:
    order = list(range(len(c.names)))
    rnd.shuffle(order)
    c.names = [c.names[i] for i in order]
    c.rows = [[r[i] for i in order] for r in c.rows]
    c.cols = {f: order.index(i) for f, i in c.cols.items()}


def _nameless(c: Case, rnd: random.Random) -> None:
    c.names = [f"Поле {i + 1}" for i in range(len(c.names))]
    _shuffle(c, rnd)
    c.names = [f"Поле {i + 1}" for i in range(len(c.names))]


def _title(c: Case, rnd: random.Random) -> None:
    c.above = [["Отчёт от 01.02.2026"], [""], ["Подготовлено автоматически"]]


def _turn(c: Case, rnd: random.Random) -> None:
    c.rows, c.origin = c.rows[:12], c.origin[:12]
    c.flip = True


def _decoy(c: Case, rnd: random.Random) -> None:
    """Рядом появляется похожая колонка — например, старая цена."""
    num = [f for f, t in c.types.items() if t in vl.NUMERIC and f in c.cols]
    if not num:
        return
    f = rnd.choice(num)
    at = c.cols[f]
    c.names.insert(at, c.names[at] + " (старая)")
    for r in c.rows:
        d = next(iter(vl.readings(c.types[f], r[at]).values()), None)
        r.insert(at, str(round(float(d[0]) * rnd.uniform(1.05, 1.4))) if d else "")
    c.cols = {k: v + (v >= at) for k, v in c.cols.items()}


def _us_dates(c: Case, rnd: random.Random) -> None:
    """Даты переписаны в порядке «месяц/день/год» — без предупреждения."""
    for f, t in c.types.items():
        if t != "date" or f not in c.cols:
            continue
        for i, r in enumerate(c.rows):
            v = c.truth[i].get(f, ("", ""))[0]
            if v:
                y, m, d = v.split("-")
                r[c.cols[f]] = f"{m}/{d}/{y}"


def _point(c: Case, rnd: random.Random) -> None:
    """Числа переписаны по-английски: 12,500.50."""
    for f, t in c.types.items():
        if t not in ("money", "number") or f not in c.cols:
            continue
        _, power = st.unit_of(c.names[c.cols[f]])
        for i, r in enumerate(c.rows):
            v = c.truth[i].get(f, ("", ""))[0]
            if v:
                v = vl._dec(Decimal(v).scaleb(-power))
                r[c.cols[f]] = f"{Decimal(v):,}" if "." in v else f"{int(v):,}"


def _digits(c: Case, rnd: random.Random) -> None:
    """В каждой восьмой строке одна цифра прочитана неверно."""
    num = [f for f, t in c.types.items() if t in vl.NUMERIC and f in c.cols]
    if not num:
        return
    for i in range(0, len(c.rows), 8):
        f = rnd.choice(num)
        s = c.rows[i][c.cols[f]]
        at = [k for k, ch in enumerate(s) if ch.isdigit()]
        if not at:
            continue
        k = rnd.choice(at)
        new = rnd.choice([d for d in "123456789" if d != s[k]])
        c.rows[i][c.cols[f]] = s[:k] + new + s[k + 1:]


def _twice(c: Case, rnd: random.Random) -> None:
    for i in sorted(rnd.sample(range(len(c.rows)), max(1, len(c.rows) // 10)), reverse=True):
        c.rows.insert(i + 1, c.rows[i][:])
        c.origin.insert(i + 1, c.origin[i])


def _cut(c: Case, rnd: random.Random) -> None:
    """Импорт оборвался: пропала треть строк, итоговая строка осталась."""
    n = len(c.rows)
    c.below = [["Всего строк: %d" % n]]
    c.dropped = n - n * 2 // 3
    c.rows, c.origin = c.rows[:n * 2 // 3], c.origin[:n * 2 // 3]


def _nocol(c: Case, rnd: random.Random) -> None:
    """Поле исчезло из материала."""
    f = rnd.choice(sorted(c.cols))
    at = c.cols.pop(f)
    c.names.pop(at)
    for r in c.rows:
        r.pop(at)
    c.cols = {k: v - (v > at) for k, v in c.cols.items()}


CASES: list[tuple[str, str, Callable[[Case, random.Random], None]]] = [
    ("shuffle", "Колонки переставлены", _shuffle), ("nameless", "Названия колонок потеряны", _nameless),
    ("title", "Над таблицей появился текст", _title), ("turn", "Таблица повёрнута набок", _turn),
    ("decoy", "Добавилась похожая колонка", _decoy), ("us_dates", "Даты записаны по-американски", _us_dates),
    ("point", "Числа записаны по-английски", _point), ("digits", "Часть цифр распознана неверно", _digits),
    ("twice", "Часть строк повторилась", _twice), ("cut", "Импорт оборвался на середине", _cut),
    ("nocol", "Одно поле исчезло", _nocol),
]


def truth_of(schema: en.Schema, layer: src.Layer, result: en.Result) -> tuple[Case, list[dict[str, tuple[str, str]]]] | None:
    """Исходная таблица и верные значения. Опираемся только на однозначное."""
    part = result["parts"][0]
    g = layer["grids"][part["grid"]]
    view = st.View(g, part["grid"], part["flip"], part["head"])
    rows = [r for r in result["rows"] if r["g"] == 0][:MAX_ROWS]
    if len(rows) < 4:
        return None
    cols = {f: c["col"] for f, c in part["cols"].items() if c["col"] is not None}
    names = [n or f"Колонка {i + 1}" for i, n in enumerate(view.names)]
    body = [[c for c in view.rows[r["r"]]] for r in rows]
    if g["kind"] == "text":                  # из текста лабораторию интересует его табличный вид
        keep = [i for i, n in enumerate(names) if n not in (src.FIRST, src.WHOLE) or i in cols.values()]
        body = [[r[i][:120] for i in keep] for r in body]
        names = [names[i] for i in keep]
        cols = {f: keep.index(c) for f, c in cols.items()}
    truth = [{f: (r["v"][f], r["x"].get(f, {}).get("u", "")) for f in cols if f in r["v"]} for r in rows]
    return Case(names, body, cols, {f["id"]: f["type"] for f in schema["fields"]}), truth


def score(case: Case, truth: list[dict[str, tuple[str, str]]], schema: en.Schema, res: en.Result) -> dict[str, int]:
    """Сверка с правдой по каждой ячейке, включая потерянные и лишние строки."""
    top = len(case.above) + 1
    good = flagged = silent = 0
    seen = set()
    for r in res["rows"]:
        i = r["r"] - top
        o = case.origin[i] if 0 <= i < len(case.origin) else None
        if o is None:
            silent += len(r["v"])
            continue
        seen.add(i)
        for f in schema["fields"]:
            want = truth[o].get(f["id"])
            if want is None:
                continue
            got = r["v"].get(f["id"])
            if got is None:
                flagged += 1
            elif f["id"] in case.cols and got == want[0]:
                good += 1
            else:
                silent += 1
    lost = [i for i in range(len(case.rows)) if i not in seen]
    silent += sum(len(truth[case.origin[i]]) for i in lost)
    if case.dropped:
        # Оборванный импорт: ошибка тихая, если материал не признал потерю.
        told = any(not x["ok"] for x in res["losses"])
        flagged += case.dropped if told else 0
        silent += 0 if told else case.dropped
    return {"good": good, "flagged": flagged, "silent": silent}


def run_case(name: str, base: Case, truth: list[dict[str, tuple[str, str]]], schema: en.Schema, seed: int) -> dict[str, Any]:
    c = copy.deepcopy(base)
    c.truth = truth
    rnd = random.Random(f"{name}:{seed}")
    fn = next(f for k, _, f in CASES if k == name)
    fn(c, rnd)
    layer = c.layer()
    return score(c, truth, schema, en.run(schema, layer))


def explore(schema: en.Schema, layer: src.Layer, result: en.Result, rounds: int = 3) -> dict[str, Any]:
    """Все порчи по нескольку раз → надёжность схемы и слабые места."""
    t = truth_of(schema, layer, result)
    if not t or not any(t[1]):
        return {"cases": [], "why": "Для проверки нужно хотя бы четыре строки с однозначными значениями"}
    base, truth = t
    out = []
    for name, title, _ in CASES:
        if name == "us_dates" and "date" not in {base.types[f] for f in base.cols}:
            continue
        if name in ("decoy", "point", "digits") and not any(base.types[f] in vl.NUMERIC for f in base.cols):
            continue
        s = {"good": 0, "flagged": 0, "silent": 0}
        for seed in range(rounds):
            for k, v in run_case(name, base, truth, schema, seed).items():
                s[k] += v
        n = max(1, sum(s.values()))
        out.append({"key": name, "title": title, **s, "verdict": "bad" if s["silent"] / n > .02 else "good" if s["good"] / n >= .9 else "ask"})
    total = {k: sum(c[k] for c in out) for k in ("good", "flagged", "silent")}
    n = max(1, sum(total.values()))
    return {"cases": out, "total": total, "safe": round(100 * (1 - total["silent"] / n), 1), "auto": round(100 * total["good"] / n, 1),
            "advice": _advice(schema, out)}


def _advice(schema: en.Schema, cases: list[dict[str, Any]]) -> list[str]:
    bad = {c["key"] for c in cases if c["silent"]}
    out = []
    if "digits" in bad:
        out.append("Ошибку в цифре видно, только когда поле связано с другими. Добавьте в схему поля, которые сходятся расчётом, "
                   "например цену, количество и сумму." if not schema.get("links") else
                   "Часть числовых полей не входит ни в один расчёт — в них неверную цифру заметить нельзя. Сверяйте их со вторым источником.")
    if bad & {"nameless", "decoy"}:
        out.append("Если источник сменит названия колонок, проверьте вопросы к материалу: содержимое двух полей похоже.")
    if "us_dates" in bad or "point" in bad:
        out.append("Поле читается по-разному в разных странах. Уточните формат у источника.")
    return out
