#!/usr/bin/env python3
"""Опыты Парсера материалов (services/doclab) на зафиксированном синтетическом наборе.

    python deploy/scripts/parser_lab_experiments.py [--json] [имя опыта …]

Без базы, сети, ИИ и Telegram; зерно фиксировано, прогон повторяется один в
один. Набор строится СВОИМ генератором, а не порчами из twin.py, иначе
лаборатория проверяла бы сама себя. Числа переносятся в docs/PARSER_LAB.md,
пороги держит tests/test_doclab_experiments.py.

Базовый способ — не чучело: шапка ищется среди первых строк, названия
сопоставляются тем же словарём синонимов, даты читаются «сначала день», у чисел
последний разделитель считается дробным, если за ним не ровно три цифры.
"""
from __future__ import annotations

import json
import random
import re
import statistics
import sys
import time
import zlib
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from services.doclab import compiler, conflict, proof, source, twin  # noqa: E402
from services.doclab import engine as en  # noqa: E402
from services.doclab import structure as st  # noqa: E402
from services.doclab import values as vl  # noqa: E402

SEED = 20261224

# ── Набор документов ────────────────────────────────────────────────────────

NOUN = "Стол Стул Лампа Шкаф Полка Кресло Диван Комод Зеркало Ковёр Вешалка Тумба".split()
ADJ = "дубовый белый складной малый угловой мягкий чёрный садовый детский офисный".split()
CITY = "Казань Самара Пермь Уфа Омск Тверь Киров Сочи".split()

DOMAINS: dict[str, dict[str, Any]] = {
    "заказы": {"goal": "название, цена, количество, сумма, дата поставки",
               "cols": [("название", "text", ["Наименование", "Товар", "Название товара", "Позиция"]),
                        ("цена", "money", ["Цена", "Цена за штуку", "Стоимость, руб", "Прайс"]),
                        ("количество", "number", ["Количество", "Кол-во", "Кол-во, шт", "Qty"]),
                        ("сумма", "money", ["Сумма", "Итоговая сумма", "Сумма, руб", "Amount"]),
                        ("дата_поставки", "date", ["Дата поставки", "Поставка", "Дата", "Date"])]},
    "скидки": {"goal": "название, цена, скидка, сумма со скидкой",
               "cols": [("название", "text", ["Наименование", "Услуга", "Название", "Позиция"]),
                        ("цена", "money", ["Цена", "Стоимость", "Прайс", "Price"]),
                        ("скидка", "percent", ["Скидка", "Скидка, %", "Discount", "Скидка клиента"]),
                        ("сумма_со_скидкой", "money", ["Сумма со скидкой", "Сумма к оплате", "Сумма", "Total amount"])]},
    "события": {"goal": "название, начало, окончание, город, количество мест",
                "cols": [("название", "text", ["Название", "Мероприятие, название", "Наименование", "Название события"]),
                         ("начало", "date", ["Начало", "Дата начала", "Старт", "Start"]),
                         ("окончание", "date", ["Окончание", "Дата окончания", "Срок окончания", "End"]),
                         ("город", "text", ["Город", "Город проведения", "City", "Город, адрес"]),
                         ("количество_мест", "number", ["Количество мест", "Кол-во мест", "Мест, количество", "Количество"])]},
}


def make_rows(rnd: random.Random, domain: str, n: int) -> list[dict[str, Any]]:
    out, used = [], set()
    while len(out) < n:
        name = f"{rnd.choice(NOUN)} {rnd.choice(ADJ)} {rnd.randrange(10, 999)}"
        if name in used:
            continue
        used.add(name)
        price = rnd.randrange(150, 40000) if rnd.random() < .6 else round(rnd.uniform(90, 9000), 2)
        y, m, d = 2026, rnd.randrange(1, 13), rnd.randrange(1, 29)
        if domain == "заказы":
            q = rnd.randrange(2, 40)
            out.append({"название": name, "цена": price, "количество": q, "сумма": round(price * q, 2), "дата_поставки": (y, m, d)})
        elif domain == "скидки":
            p = rnd.choice([5, 7, 10, 12, 15, 20, 25, 30])
            out.append({"название": name, "цена": price, "скидка": p, "сумма_со_скидкой": round(price * (100 - p) / 100 + 1e-9, 2)})
        else:
            m2, d2 = (m, d + rnd.randrange(0, 28 - d + 1))
            out.append({"название": "Встреча " + name, "начало": (y, m, d), "окончание": (y, m2, d2), "город": rnd.choice(CITY),
                        "количество_мест": rnd.randrange(20, 900)})
    return out


def canon(typ: str, v: Any) -> str:
    if v is None:
        return ""
    if typ == "date":
        return "%04d-%02d-%02d" % v
    if typ in vl.NUMERIC:
        return vl._dec(vl.Decimal(str(v)))
    return str(v)


STYLE_RU = {"num": "ru", "date": "dmy."}
STYLE_EN = {"num": "en", "date": "mdy/"}


def show(typ: str, v: Any, style: dict[str, str]) -> str:
    if typ == "date":
        y, m, d = v
        return {"dmy.": f"{d:02d}.{m:02d}.{y}", "dmy/": f"{d:02d}/{m:02d}/{y}", "mdy/": f"{m:02d}/{d:02d}/{y}", "iso": f"{y}-{m:02d}-{d:02d}",
                "txt": f"{d} {'января февраля марта апреля мая июня июля августа сентября октября ноября декабря'.split()[m - 1]} {y}"}[style["date"]]
    if typ in vl.NUMERIC:
        s = f"{v:,.2f}" if isinstance(v, float) and v != int(v) else f"{int(v):,}"
        if typ == "percent":
            return s + "%"
        return s if style["num"] == "en" else s.replace(",", "\u00a0").replace(".", ",") if style["num"] == "ru" \
            else s.replace(",", "@").replace(".", ",").replace("@", ".")
    return str(v)


class Doc:
    """Документ и правда о нём: строка → {поле: каноническое значение}."""

    def __init__(self, domain: str, rows: list[dict[str, Any]], style: dict[str, str], heads: list[str]):
        self.domain, self.rows = domain, rows
        self.spec = DOMAINS[domain]["cols"]
        self.order = [c[0] for c in self.spec]
        self.heads = dict(zip(self.order, heads))
        self.style = style
        self.cells = [{f: show(t, r[f], style) for f, t, _ in self.spec} for r in rows]
        self.truth: list[dict[str, str]] = [{f: canon(t, r[f]) for f, t, _ in self.spec} for r in rows]
        self.extra: dict[str, list[str]] = {}
        self.above: list[list[str]] = []
        self.below: list[list[str]] = []
        self.flip = False
        self.lost = 0
        self.hurt: set[tuple[int, str]] = set()

    def layer(self) -> dict[str, Any]:
        w = len(self.order)
        rows = [r + [""] * (w - len(r)) for r in self.above] + [[self.heads[f] for f in self.order]]
        rows += [[self.extra[f][i] if f in self.extra else c.get(f, "") for f in self.order] for i, c in enumerate(self.cells)]
        rows += [r + [""] * (w - len(r)) for r in self.below]
        self.top = len(self.above) + 1
        if self.flip:
            rows = [list(c) for c in zip(*rows)]
        return {"kind": "text", "grids": [{"name": "Т", "kind": "table", "rows": rows}], "text": ""}


def sample_doc(rnd: random.Random, domain: str, n: int = 40) -> Doc:
    return Doc(domain, make_rows(rnd, domain, n), STYLE_RU, [c[2][0] for c in DOMAINS[domain]["cols"]])


# Дрейфы — независимо от twin.CASES.
def d_same(d: Doc, r: random.Random) -> None: ...


def d_order(d: Doc, r: random.Random) -> None:
    r.shuffle(d.order)


def d_synonyms(d: Doc, r: random.Random) -> None:
    for f, _, hs in d.spec:
        d.heads[f] = r.choice(hs[1:])


def d_noheads(d: Doc, r: random.Random) -> None:
    r.shuffle(d.order)
    for i, f in enumerate(d.order):
        d.heads[f] = f"Column{i + 1}"


def d_wrapped(d: Doc, r: random.Random) -> None:
    d.above = [["ООО «Пример»"], ["Выгрузка за период", "", "стр. 1"], []]
    d.below = [["Документ сформирован автоматически"]]
    r.shuffle(d.order)


def d_locale(d: Doc, r: random.Random) -> None:
    d.style = STYLE_EN
    d.cells = [{f: show(t, row[f], d.style) for f, t, _ in d.spec} for row in d.rows]


def d_flip(d: Doc, r: random.Random) -> None:
    d.rows, d.cells, d.truth = d.rows[:14], d.cells[:14], d.truth[:14]
    d.flip = True


def d_decoy(d: Doc, r: random.Random) -> None:
    num = [f for f, t, _ in d.spec if t == "money"] or [f for f, t, _ in d.spec if t == "number"]
    f = r.choice(num)
    t = next(t for g, t, _ in d.spec if g == f)
    d.extra["лишняя"] = [show(t, round(row[f] * r.uniform(1.03, 1.5), 2) if t == "money" else int(row[f] * r.uniform(1.03, 1.5)) + 1, d.style) for row in d.rows]
    d.order.insert(d.order.index(f), "лишняя")
    d.heads["лишняя"] = "Прошлый период"


def d_missing(d: Doc, r: random.Random) -> None:
    f = r.choice(d.order)
    d.order.remove(f)
    for t in d.truth:
        t[f] = ""


def d_misread(d: Doc, r: random.Random) -> None:
    look = {"0": "8", "1": "7", "3": "8", "5": "6", "6": "8", "7": "1", "8": "3", "9": "4", "4": "9", "2": "7"}
    num = [f for f, t, _ in d.spec if t in ("money", "number")]
    for i in range(3, len(d.cells), 9):
        f = r.choice(num)
        s = d.cells[i][f]
        at = r.choice([k for k, ch in enumerate(s) if ch.isdigit()])
        d.cells[i][f] = s[:at] + look[s[at]] + s[at + 1:]
        d.hurt.add((i, f))


def d_storm(d: Doc, r: random.Random) -> None:
    """Всё сразу: мало строк, пропуски, чужой формат, шапка-синонимы или без шапки, лишняя колонка, текст вокруг."""
    n = r.randrange(8, 16)
    d.rows, d.truth = d.rows[:n], d.truth[:n]
    d.style = r.choice([STYLE_EN, STYLE_RU, {"num": "de", "date": "dmy/"}, {"num": "ru", "date": "iso"}])
    d.cells = [{f: show(t, row[f], d.style) for f, t, _ in d.spec} for row in d.rows]
    for i in range(n):
        if r.random() < .3:
            f = r.choice([f for f, _, _ in d.spec[1:]])
            d.cells[i][f], d.truth[i][f] = r.choice(["", "—", "н/д", "уточняется"]), ""
    r.choice([d_synonyms, d_noheads])(d, r)
    if r.random() < .5:
        d_decoy(d, r)
        d.heads["лишняя"] = r.choice(["Прошлый период", "Column8", "Цена закупки"])
    d.above = [["Выгрузка"], ["", "на 01.02.2026"]]


DRIFTS = {"всё сразу": d_storm, "как в образце": d_same, "другой порядок колонок": d_order, "названия-синонимы": d_synonyms, "названия потеряны": d_noheads,
          "текст вокруг таблицы": d_wrapped, "сменилась страна формата": d_locale, "таблица набок": d_flip, "похожая лишняя колонка": d_decoy,
          "поле исчезло": d_missing, "ошибки распознавания": d_misread}


# ── Базовый способ ──────────────────────────────────────────────────────────

def base_number(s: str) -> str | None:
    s = re.sub(r"[^\d.,\-]", "", s.replace("−", "-"))
    if not re.search(r"\d", s):
        return None
    last = max(s.rfind("."), s.rfind(","))
    if last >= 0:
        tail = s[last + 1:]
        many = s.count(s[last]) > 1
        s = re.sub(r"[.,]", "", s) if len(tail) == 3 or many else re.sub(r"[.,]", "", s[:last]) + "." + tail
    try:
        return vl._dec(vl.Decimal(s))
    except ArithmeticError:
        return None


def base_date(s: str) -> str | None:
    for order in ("dmy", "mdy"):
        r = vl._date(s, order)
        if r:
            return r[0]
    return None


def base_value(typ: str, raw: str) -> str | None:
    if vl.blank(raw):
        return None
    if typ == "date":
        return base_date(raw)
    if typ in vl.NUMERIC:
        return base_number(raw)
    return " ".join(raw.split())


def baseline(schema: en.Schema, layer: dict[str, Any], sample_cols: dict[str, int]) -> list[tuple[int, dict[str, str]]]:
    rows = layer["grids"][0]["rows"]
    head = next((i for i, r in enumerate(rows) if sum(bool(c.strip()) for c in r) >= max(2, .6 * len(r))), 0)
    cols: dict[str, int] = {}
    for f in schema["fields"]:
        best = max(range(len(rows[head])), key=lambda c: max(st.name_sim(h, rows[head][c]) for h in [f["title"], *f["hints"]]))
        if max(st.name_sim(h, rows[head][best]) for h in [f["title"], *f["hints"]]) >= .5 and best not in cols.values():
            cols[f["id"]] = best
        elif sample_cols[f["id"]] < len(rows[head]):
            cols[f["id"]] = sample_cols[f["id"]]       # запасной ход обычных разборщиков: «та же позиция»
    out = []
    for i, r in enumerate(rows[head + 1:], head + 1):
        if sum(bool(c.strip()) for c in r) < 2:
            continue
        vals = {f["id"]: v for f in schema["fields"] if f["id"] in cols and (v := base_value(f["type"], r[cols[f["id"]]])) is not None}
        out.append((i, vals))
    return out


# ── Подсчёт ─────────────────────────────────────────────────────────────────

def schema_for(d: Doc) -> en.Schema:
    s = compiler.compile_goal(DOMAINS[d.domain]["goal"], d.layer())["schema"]
    for f, (fid, _, _) in zip(s["fields"], d.spec):
        old, f["id"] = f["id"], fid
        for x in s["links"]:
            for k in "abc":
                x[k] = fid if x[k] == old else x[k]
    return compiler.check_schema(s)


def tally(d: Doc, got: list[tuple[int, dict[str, str]]], flags: int = 0) -> dict[str, int]:
    r = {"right": 0, "wrong": 0, "all": sum(1 for t in d.truth for v in t.values() if v), "asked": flags}
    for i, vals in got:
        t = d.truth[i] if 0 <= i < len(d.truth) else {}
        for f, v in vals.items():
            if v == t.get(f) and v:
                r["right"] += 1
            else:
                r["wrong"] += 1
    return r


def ours(d: Doc, schema: en.Schema, **kw: Any) -> tuple[dict[str, int], en.Result]:
    res = en.run(schema, d.layer(), **kw)
    return tally(d, [(r["r"] - d.top, r["v"]) for r in res["rows"]], len(res["questions"])), res


def _sum(rs: list[dict[str, int]]) -> dict[str, float]:
    s = {k: sum(r[k] for r in rs) for k in ("right", "wrong", "all", "asked")}
    given = s["right"] + s["wrong"]
    return {"precision": round(s["right"] / given, 4) if given else 1.0, "recall": round(s["right"] / s["all"], 4),
            "silent": round(s["wrong"] / s["all"], 4), "questions": round(s["asked"] / len(rs), 2)}


def corpus(reps: int, drift: str, salt: str = "") -> list[tuple[Doc, en.Schema, dict[str, int]]]:
    out = []
    for dom in DOMAINS:
        for k in range(reps):
            rnd = random.Random(f"{SEED}:{dom}:{drift}:{k}:{salt}")
            sm = sample_doc(rnd, dom)
            schema = schema_for(sm)
            d = sample_doc(rnd, dom)
            DRIFTS[drift](d, rnd)
            out.append((d, schema, {f: i for i, f in enumerate(sm.order)}))
    return out


# ── Опыты ───────────────────────────────────────────────────────────────────

def drift(reps: int = 6) -> dict[str, Any]:
    """Смена формата: базовый способ против Парсера, по каждой причине."""
    out = {}
    tb, to = [], []
    for name in DRIFTS:
        b, o = [], []
        for d, schema, pos in corpus(reps, name):
            layer = d.layer()
            b.append(tally(d, [(i - d.top, v) for i, v in _unflip(d, baseline(schema, layer, pos))]))
            o.append(ours(d, schema)[0])
        out[name] = {"base": _sum(b), "ours": _sum(o)}
        tb += b
        to += o
    return {"by": out, "base": _sum(tb), "ours": _sum(to)}


def _unflip(d: Doc, got: list[tuple[int, dict[str, str]]]) -> list[tuple[int, dict[str, str]]]:
    return [(-1 if d.flip else i, v) for i, v in got]


def links(reps: int = 10) -> dict[str, Any]:
    """Связи как отпечаток: какая улика узнаёт колонку, когда названий нет."""
    sets = {"названия": ("name",), "+ тип": ("name", "type"), "+ содержимое": ("name", "type", "profile"),
            "+ связи": ("name", "type", "profile", "links")}
    out: dict[str, Any] = {k: {"right": 0, "wrong": 0, "asked": 0, "all": 0} for k in sets}
    for dom in ("заказы", "скидки"):
        for k in range(reps):
            rnd = random.Random(f"{SEED}:links:{dom}:{k}")
            schema = schema_for(sample_doc(rnd, dom))
            d = sample_doc(rnd, dom)
            d_noheads(d, rnd)
            if k % 2:                            # половина — с посторонней числовой колонкой того же вида
                d_decoy(d, rnd)
                d.heads["лишняя"] = "Column9"
            v = st.layouts(d.layer()["grids"][0], 0)[0][1]
            for name, use in sets.items():
                m = st.match(v, schema["fields"], schema["links"], use=use)
                for f, x in m.items():
                    o = out[name]
                    o["all"] += 1
                    if x["col"] is None or st.doubtful(x):
                        o["asked"] += 1
                    elif d.order[x["col"]] == f:
                        o["right"] += 1
                    else:
                        o["wrong"] += 1
    return out


def readings(reps: int = 60) -> dict[str, Any]:
    """Двусмысленные даты и числа: угадать или спросить. Прочтения сменяются случайно."""
    r = {"base_wrong": 0, "ours_wrong": 0, "ours_right": 0, "asked_cells": 0, "questions": 0, "all": 0, "after_answers_right": 0}
    for k in range(reps):
        rnd = random.Random(f"{SEED}:read:{k}")
        style = rnd.choice(["dmy.", "dmy/", "mdy/", "iso", "txt"])
        rows = [(2026, rnd.randrange(1, 13), rnd.randrange(1, 29 if k % 3 else 13)) for _ in range(12)]
        raws = [show("date", x, {"date": style}) for x in rows]
        num = rnd.choice(["ru", "en", "de"])
        vals = [rnd.choice([rnd.randrange(1000, 9999), round(rnd.uniform(1, 9000), 2)]) if k % 2 else rnd.randrange(1000, 99999) for _ in rows]
        nraw = [show("number", x, {"num": num}) for x in vals]
        layer = {"kind": "text", "text": "", "grids": [{"name": "Т", "kind": "table", "rows": [["Дата", "Вес"], *map(list, zip(raws, nraw))]}]}
        schema = {"fields": [{"id": "d", "title": "Дата", "type": "date", "hints": []}, {"id": "n", "title": "Вес", "type": "number", "hints": []}]}
        truth = [{"d": canon("date", x), "n": canon("number", v)} for x, v in zip(rows, vals)]
        res = en.run(schema, layer)
        right = {"d": "dmy" if style.startswith("dmy") else "mdy", "n": "point" if num == "en" else "comma"}
        ans = {"readings": {q["field"]: right[q["field"]] for q in res["questions"] if q["kind"] == "reading"}}
        res2 = en.run(schema, layer, ans)
        r["questions"] += len(res["questions"])
        for t, row, row2, a, b in zip(truth, res["rows"], res2["rows"], raws, nraw):
            for f, raw in (("d", a), ("n", b)):
                r["all"] += 1
                r["base_wrong"] += base_value("date" if f == "d" else "number", raw) != t[f]
                got = row["v"].get(f)
                r["asked_cells"] += got is None
                r["ours_wrong"] += got is not None and got != t[f]
                r["ours_right"] += got == t[f]
                r["after_answers_right"] += row2["v"].get(f) == t[f]
    return r


def misread(reps: int = 12) -> dict[str, Any]:
    """Одна неверная цифра: замечена ли, названа ли ячейка, верна ли подсказка."""
    r = {"hurt": 0, "noticed": 0, "fix_offered": 0, "fix_right": 0, "false_alarms": 0, "clean_rows": 0}
    for dom in ("заказы", "скидки"):
        for k in range(reps):
            rnd = random.Random(f"{SEED}:mis:{dom}:{k}")
            schema = schema_for(sample_doc(rnd, dom))
            d = sample_doc(rnd, dom)
            d_misread(d, rnd)
            _, res = ours(d, schema)
            hurt = {i: f for i, f in d.hurt}
            for row in res["rows"]:
                i = row["r"] - d.top
                bad = row.get("bad")
                if i not in hurt:
                    r["clean_rows"] += 1
                    r["false_alarms"] += bool(bad)
                    continue
                r["hurt"] += 1
                r["noticed"] += bool(bad)
                if bad and bad["fix"]:
                    r["fix_offered"] += 1
                    r["fix_right"] += bad["fix"]["field"] == hurt[i] and bad["fix"]["value"] == d.truth[i][hurt[i]]
    return r


def loss(reps: int = 25) -> dict[str, Any]:
    """Оборванный или дырявый импорт: чем он себя выдаёт."""
    out = {}
    for sign in ("итог", "число позиций", "нумерация", "ничего"):
        found = false = 0
        for k in range(reps):
            rnd = random.Random(f"{SEED}:loss:{sign}:{k}")
            for broken in (False, True):
                d = sample_doc(rnd, "заказы", 30)
                if sign == "нумерация":
                    d.extra["№"] = [str(i + 1) for i in range(30)]
                    d.order.insert(0, "№")
                    d.heads["№"] = "№"
                if sign == "итог":
                    row = [""] * len(d.order)
                    row[0], row[d.order.index("сумма")] = "Итого", show("money", round(sum(x["сумма"] for x in d.rows), 2), d.style)
                    d.below = [row]
                if sign == "число позиций":
                    d.below = [["Всего позиций: 30"]]
                if broken:
                    cut = set(range(20, 30)) if k % 2 and sign != "нумерация" else set(rnd.sample(range(1, 29), 4))
                    keep = [i for i in range(30) if i not in cut]
                    d.cells, d.truth = [d.cells[i] for i in keep], [d.truth[i] for i in keep]
                    d.extra = {f: [v[i] for i in keep] for f, v in d.extra.items()}
                told = any(not x["ok"] for x in ours(d, schema_for(sample_doc(rnd, "заказы")))[1]["losses"])
                found += broken and told
                false += (not broken) and told
        out[sign] = {"found": round(found / reps, 3), "false": round(false / reps, 3)}
    return out


def proofs(n: int = 4000) -> dict[str, Any]:
    """Проверяющий: ловит подмены, не ругает верное, расходится ли с основным читателем."""
    rnd = random.Random(f"{SEED}:proof")
    ok = bad_caught = bad = 0
    why: dict[str, int] = {}
    for d, schema, _ in corpus(2, "другой порядок колонок", "p") + corpus(2, "сменилась страна формата", "p"):
        layer = d.layer()
        res = en.run(schema, layer)
        for row in res["rows"][:12]:
            for f in schema["fields"]:
                p = en.proof_of(schema, layer, res, row, f["id"])
                if p["status"] != "ok":
                    continue
                msg = proof.check(layer, p)
                ok += not msg
                why[msg] = why.get(msg, 0) + bool(msg)
                q = json.loads(json.dumps(p))
                how = rnd.randrange(5)
                if how == 0:
                    q["v"] = q["v"][:-1] + ("1" if q["v"][-1:] != "1" else "2")
                elif how == 1:
                    q["at"][1] += 1
                elif how == 2:
                    q["raw"] += "0"
                elif how == 3:
                    q["layer"] = "0" * 64
                else:
                    q["u"] = "USD" if q["u"] != "USD" else "EUR"
                bad += 1
                bad_caught += bool(proof.check(layer, q))
    agree = total = 0
    diff = []
    for _ in range(n):
        typ = rnd.choice(["money", "number", "percent", "date"])
        raw = _fuzz(rnd, typ)
        for name, (v, u) in vl.readings(typ, raw).items():
            total += 1
            got = proof.reread(typ, name, raw)
            same = got is not None and got[1] == u and (str(got[0]) == v if typ == "date" else got[0] == proof.Fraction(v))
            agree += same
            if not same and len(diff) < 5:
                diff.append([typ, name, raw, v, u, str(got)])
    return {"checked": ok, "rejected_right": sum(why.values()), "tampered": bad, "caught": bad_caught, "readers_total": total, "readers_agree": agree, "diff": diff}


def _fuzz(rnd: random.Random, typ: str) -> str:
    if typ == "date":
        x = (rnd.randrange(1990, 2030), rnd.randrange(1, 13), rnd.randrange(1, 29))
        s = show("date", x, {"date": rnd.choice(["dmy.", "dmy/", "mdy/", "iso", "txt"])})
        return rnd.choice([s, " " + s, s + (" г." if s[-1].isdigit() and "-" not in s else ""), s.replace("20", "", 1) if "/" in s and s.endswith(("2026", "2025")) else s])
    v = rnd.choice([rnd.randrange(0, 10), rnd.randrange(10 ** 3, 10 ** 7), round(rnd.uniform(0, 10 ** 5), 2)])
    s = show("number", v, {"num": rnd.choice(["ru", "en", "de"])})
    if rnd.random() < .1:
        s = "-" + s
    if typ == "money":
        s = rnd.choice(["{} ₽", "{} руб.", "${}", "{} €", "{}", "{} тыс. руб.", "{} млн ₽", "{}₸", "{} USD"]).format(s)
    return s + rnd.choice(["%", " %"]) if typ == "percent" else s


LABELS = ("same", "gap", "unknown", "version", "reading", "misread", "unit", "inside", "conflict")


def contradictions(reps: int = 40) -> dict[str, Any]:
    """Вид расхождения: размеченные пары против «строки не равны» и против большинства."""
    conf: dict[str, dict[str, int]] = {k: {} for k in LABELS}
    raw_alarm = vote_pick = quiet = 0
    loud = 0
    rnd = random.Random(f"{SEED}:conf")
    schema = {"fields": [{"id": "k", "title": "Товар", "type": "text", "key": True, "hints": []}, {"id": "p", "title": "Цена", "type": "money", "hints": []},
                         {"id": "q", "title": "Количество", "type": "number", "hints": []}, {"id": "s", "title": "Сумма", "type": "money", "hints": []}],
              "links": [{"op": "mul", "a": "p", "b": "q", "c": "s"}]}

    def grid(rows: list[list[str]]) -> dict[str, Any]:
        return {"kind": "text", "text": "", "grids": [{"name": "Т", "kind": "table", "rows": [["Товар", "Цена", "Количество", "Сумма"], *rows]}]}

    def filler(st_: str) -> list[list[str]]:
        out = []
        for i in range(6):
            p, q = rnd.randrange(1100, 9999), rnd.randrange(2, 30)
            out.append([f"Прочее {i}", show("money", p + (.5 if st_ else 0), {"num": st_ or "ru"}), str(q), show("money", (p + (.5 if st_ else 0)) * q, {"num": st_ or "ru"})])
        return out

    for want in LABELS:
        for _ in range(reps):
            p, q = rnd.randrange(1100, 9999), rnd.randrange(2, 30)
            a = ["Стол", show("money", p, {"num": "ru"}) + " ₽", str(q), show("money", p * q, {"num": "ru"}) + " ₽"]
            b = ["стол", f"{p} руб.", str(q), f"{p * q} руб."]
            vb, extra = 1, []
            other = p + rnd.randrange(200, 900) * rnd.choice([1, -1])
            if want == "gap":
                b[1] = b[3] = ""
            elif want == "unknown":
                b[1], b[3] = "уточняется", ""
            elif want == "version":
                b[1], b[3], vb = f"{other} руб.", f"{other * q} руб.", 2
            elif want == "reading":
                b[1], b[3] = f"{p // 1000},{p % 1000:03d}", ""
            elif want == "misread":
                s = str(p)
                at = rnd.randrange(len(s))
                b[1] = s[:at] + {"0": "8", "1": "7", "2": "7", "3": "8", "4": "9", "5": "6", "6": "8", "7": "1", "8": "3", "9": "4"}[s[at]] + s[at + 1:] + " руб."
            elif want == "unit":
                b[1], b[3] = f"{p} $", ""
            elif want == "inside":
                extra = [["стол", f"{other} руб.", str(q), f"{other * q} руб."]]
            elif want == "conflict":
                b[1], b[3] = f"{other} руб.", f"{other * q} руб."
            la, lb = grid([a, *filler("")]), grid([b, *extra, *([] if want == "reading" else filler(""))])
            rows = []
            for src, layer in (("A", la), ("B", lb)):
                res = en.run(schema, layer)
                for i, row in enumerate(res["rows"]):
                    if conflict.entity_key(schema, row) == "стол":
                        same_line = want == "version"
                        rows.append({"src": src, "line": "A" if same_line else src, "ver": vb if src == "B" else 1, "i": i, "row": row,
                                     "lv": {f: en.level(res, row, f) for f in ("p", "q", "s")}})
            got = conflict.entity(schema, rows)["p"]["kind"]
            conf[want][got] = conf[want].get(got, 0) + 1
            if want == "same":
                raw_alarm += a[1] != b[1]
                quiet += 1
            elif want not in ("gap", "version"):
                vote_pick += base_number(b[1]) is not None or want == "unknown"
                loud += 1
    right = sum(conf[k].get(k, 0) for k in LABELS)
    return {"confusion": conf, "accuracy": round(right / (reps * len(LABELS)), 4), "raw_false_alarm": round(raw_alarm / quiet, 3),
            "vote_silently_picks": round(vote_pick / loud, 3)}


PAIR = {"shuffle": "другой порядок колонок", "nameless": "названия потеряны", "title": "текст вокруг таблицы", "turn": "таблица набок",
        "decoy": "похожая лишняя колонка", "point": "сменилась страна формата", "digits": "ошибки распознавания", "nocol": "поле исчезло"}


def prediction(reps: int = 4) -> dict[str, Any]:
    """Лаборатория до запуска против того, что случилось на независимом наборе."""
    xs, ys, table = [], [], {}
    auto: list[tuple[float, float]] = []
    for dom in DOMAINS:
        rnd = random.Random(f"{SEED}:pred:{dom}")
        sm = sample_doc(rnd, dom)
        layer = sm.layer()
        for strong in (True, False):
            schema = schema_for(sm)
            if not strong:                    # слабая схема: без связей, содержимого и подсказок
                schema["links"] = []
                for f in schema["fields"]:
                    f["profile"], f["hints"] = {}, []
                    f["type"] = "text" if f["type"] in ("money", "date") else f["type"]
            _predict(dom + ("" if strong else " (слабая схема)"), dom, schema, layer, reps, xs, ys, table, auto)
    err = statistics.mean(abs(a - b) for a, b in zip(xs, ys))
    warn = [(a > .02, b > .02) for a, b in zip(xs, ys)]
    return {"cases": len(xs), "mean_error": round(err, 4), "caught": sum(a and b for a, b in warn), "missed": sum(b and not a for a, b in warn),
            "extra": sum(a and not b for a, b in warn), "auto_correlation": round(statistics.correlation(*zip(*auto)), 3),
            "auto_mean_error": round(statistics.mean(abs(a - b) for a, b in auto), 3), "table": table}


def _predict(label: str, dom: str, schema: en.Schema, layer: dict[str, Any], reps: int, xs: list[float], ys: list[float], table: dict[str, Any],
             auto: list[tuple[float, float]]) -> None:
    text = {f["id"] for f in schema["fields"] if f["type"] == "text"}
    rep = {c["key"]: c for c in twin.explore(schema, layer, en.run(schema, layer), rounds=3)["cases"]}
    for key, name in PAIR.items():
        if key not in rep:
            continue
        c = rep[key]
        guess = c["silent"] / max(1, c["good"] + c["flagged"] + c["silent"])
        real = []
        for k in range(reps):
            d = sample_doc(random.Random(f"{SEED}:pred:{dom}:{key}:{k}"), dom)
            DRIFTS[name](d, random.Random(f"{key}:{k}"))
            if text - {f for f, t, _ in d.spec if t == "text"}:      # текстовое поле хранит запись как есть
                for t, raw in zip(d.truth, d.cells):
                    t.update({f: " ".join(raw[f].split()) if t[f] else "" for f in text})
            real.append(ours(d, schema)[0])
        fact = _sum(real)["silent"]
        xs.append(guess)
        ys.append(fact)
        auto.append((c["good"] / max(1, c["good"] + c["flagged"] + c["silent"]), _sum(real)["recall"]))
        table[f"{label} · {name}"] = [round(guess, 3), round(fact, 3)]


GOALS = [
    ("заказы", "вытащи название, цену в рублях и дату поставки", {"название", "цена", "дата_поставки"}, 0),
    ("заказы", "Нужны все товары: цена, кол-во и сумма", {"название", "цена", "количество", "сумма"}, 0),
    ("заказы", "по каждому товару стоимость и срок поставки", {"название", "цена", "дата_поставки"}, 0),
    ("заказы", "наименование; количество; вес брутто", {"название", "количество"}, 1),
    ("заказы", "название, цена больше 1000", {"название", "цена"}, 0),
    ("заказы", "покажи позиции и сумму, обязательно дату", {"название", "сумма", "дата_поставки"}, 0),
    ("заказы", "название, производитель, цена", {"название", "цена"}, 1),
    ("скидки", "услуга, цена, процент скидки, сумма к оплате", {"название", "цена", "скидка", "сумма_со_скидкой"}, 0),
    ("скидки", "собери название и скидку", {"название", "скидка"}, 0),
    ("скидки", "название, сумма со скидкой, телефон менеджера", {"название", "сумма_со_скидкой"}, 1),
    ("скидки", "цена и сумма со скидкой по каждой услуге", {"название", "цена", "сумма_со_скидкой"}, 0),
    ("события", "название мероприятия, дата начала, город", {"название", "начало", "город"}, 0),
    ("события", "что, где и когда: название, город, начало, окончание", {"название", "город", "начало", "окончание"}, 0),
    ("события", "город и количество мест", {"город", "количество_мест"}, 0),
    ("события", "название, спонсор, количество мест", {"название", "количество_мест"}, 1),
    ("события", "название, срок окончания", {"название", "окончание"}, 0),
]


def goals() -> dict[str, Any]:
    """Описание словами → поля. Чего в материале нет, должно быть названо, а не подставлено."""
    tp = fp = fn = miss_ok = miss_all = silent = 0
    errors = []
    for dom, text, want, lacks in GOALS:
        d = sample_doc(random.Random(f"{SEED}:goal:{dom}"), dom)
        r = compiler.compile_goal(text, d.layer())
        back = {h: f for f, h in d.heads.items()}
        got = {back[f["hints"][0]] for f in r["schema"]["fields"] if f["hints"]}
        doubt = {back[f["hints"][0]] for f in r["schema"]["fields"] if f["hints"] and f.get("doubt")}
        tp += len(got & want)
        fp += len(got - want)
        fn += len(want - got)
        silent += len(got - want - doubt)
        miss_all += lacks
        named = len(r["missing"]) + len(r["unclear"])
        miss_ok += min(lacks, named)
        if got != want or named != lacks:
            errors.append([text, sorted(got ^ want), r["missing"], r["unclear"]])
    return {"requests": len(GOALS), "precision": round(tp / max(1, tp + fp), 3), "recall": round(tp / (tp + fn), 3), "absent_named": f"{miss_ok}/{miss_all}",
            "silent": silent, "errors": errors}


def levels(reps: int = 4) -> dict[str, Any]:
    """Что значит «уверенность»: доля верных на каждом уровне против произведения вероятностей."""
    hit: dict[str, list[int]] = {}
    prob: dict[str, list[int]] = {}
    for name in DRIFTS:
        for d, schema, _ in corpus(reps, name, "lv"):
            _, res = ours(d, schema)
            for row in res["rows"]:
                t = d.truth[row["r"] - d.top] if row["r"] - d.top < len(d.truth) else {}
                for f, v in row["v"].items():
                    good = v == t.get(f)
                    hit.setdefault(en.level(res, row, f), []).append(good)
                    c = res["parts"][row["g"]]["cols"][f]
                    raws = [r2["v"].get(f) for r2 in res["rows"]]
                    p = (1 - 2.718 ** (-max(0.0, c["margin"]) * 3)) * (sum(x is not None for x in raws) / len(raws))
                    prob.setdefault(f"{min(9, int(p * 10)) / 10:.1f}", []).append(good)
    ece = sum(len(v) * abs(sum(v) / len(v) - (float(k) + .05)) for k, v in prob.items()) / sum(map(len, prob.values()))
    return {"levels": {k: [round(sum(v) / len(v), 4), len(v)] for k, v in hit.items()}, "product_ece": round(ece, 3),
            "product": {k: [round(sum(v) / len(v), 3), len(v)] for k, v in sorted(prob.items())}}


def compression(reps: int = 12) -> dict[str, Any]:
    """ОТВЕРГНУТО: узнавать колонку по сжатию (NCD) вместо профиля. Измеряем без названий и связей."""
    def ncd(a: list[str], b: list[str]) -> float:
        x, y = "\n".join(a).encode(), "\n".join(b).encode()
        cx, cy, cxy = (len(zlib.compress(z, 9)) for z in (x, y, x + b"\n" + y))
        return (cxy - min(cx, cy)) / max(cx, cy)
    right = {"сжатие": 0, "профиль": 0}
    total = 0
    for dom in DOMAINS:
        for k in range(reps):
            rnd = random.Random(f"{SEED}:ncd:{dom}:{k}")
            a, b = sample_doc(rnd, dom), sample_doc(rnd, dom)
            fs = a.order
            ca, cb = ({f: [c[f] for c in d.cells] for f in fs} for d in (a, b))
            for name, w in (("сжатие", [[-ncd(ca[f], cb[g]) for g in fs] for f in fs]),
                            ("профиль", [[st.profile_sim(st.profile(ca[f]), st.profile(cb[g])) for g in fs] for f in fs])):
                right[name] += sum(i == j for i, j in enumerate(st.solve(w)[1]))
            total += len(fs)
    return {k: round(v / total, 4) for k, v in right.items()}


def copies(reps: int = 300) -> dict[str, Any]:
    """Копии источников не голосуют: большинство против счёта независимых. Копия выдаёт себя общими ошибками."""
    rnd = random.Random(f"{SEED}:copy")
    res = {"majority": 0, "clusters": 0, "no_copy_majority": 0, "no_copy_clusters": 0, "n": 0}
    for _ in range(reps):
        n = 30
        truth = [rnd.randrange(100, 9999) for _ in range(n)]

        def src(err: float) -> list[int]:
            return [t if rnd.random() > err else rnd.randrange(100, 9999) for t in truth]
        good, weak = [src(.1), src(.1)], src(.3)
        dirty = [good[0], good[1], weak, *([x if rnd.random() > .02 else rnd.randrange(100, 9999) for x in weak] for _ in range(2))]
        clean = [src(.1), src(.1), src(.3), src(.3), src(.3)]
        for name, ss in (("", dirty), ("no_copy_", clean)):
            heads = conflict.families({q: {(str(k), "v"): str(x) for k, x in enumerate(z)} for q, z in enumerate(ss)})
            groups = [[q] for q in heads if heads[q] == q]
            for k in range(n):
                votes: dict[int, int] = {}
                for s in ss:
                    votes[s[k]] = votes.get(s[k], 0) + 1
                ind: dict[int, int] = {}
                for g in groups:
                    v = ss[g[0]][k]
                    ind[v] = ind.get(v, 0) + 1
                res[name + "majority"] += max(votes, key=votes.get) == truth[k]
                res[name + "clusters"] += max(ind, key=ind.get) == truth[k]
        res["n"] += n
    return {k: round(v / res["n"], 4) for k, v in res.items() if k != "n"}


ALL = {f.__name__: f for f in (drift, links, readings, misread, loss, proofs, contradictions, prediction, goals, levels, compression, copies)}


def main() -> None:
    names = [a for a in sys.argv[1:] if not a.startswith("-")] or list(ALL)
    out = {}
    for n in names:
        t = time.perf_counter()
        out[n] = ALL[n]()
        if "--json" not in sys.argv:
            print(f"\n== {n} ({time.perf_counter() - t:.1f} с): {(ALL[n].__doc__ or '').strip()}")
            print(json.dumps(out[n], ensure_ascii=False, indent=1) if len(json.dumps(out[n])) > 300 else json.dumps(out[n], ensure_ascii=False))
    if "--json" in sys.argv:
        print(json.dumps(out, ensure_ascii=False))


if __name__ == "__main__":
    main()
