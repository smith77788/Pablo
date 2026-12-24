"""Структура сетки: где шапка, где данные, где итоги и какая колонка чему отвечает.

Ни один шаг не выбирает молча. Каждая строка попадает в учёт с причиной, а
сопоставление полей и колонок — это задача о назначениях, где для каждого
поля известен ЗАПАС: насколько хуже лучший вариант без этой колонки. Маленький
запас означает «почти так же хорошо подходит другая», и это вопрос человеку.
"""
from __future__ import annotations

import re
from decimal import Decimal
from difflib import SequenceMatcher
from functools import lru_cache
from statistics import median
from typing import Any

from services.doclab import invariants as iv
from services.doclab import values as vl

SAMPLE = 300
TOTAL_RE = re.compile(r"^\W*(?:итого|всего|общий итог|сумма итого|total|grand total|subtotal)\b", re.I)
_THING = r"(?:позици|строк|запис|наименован|товар|items|rows|records)"
COUNT_RE = re.compile(rf"(?:всего|итого|total)[^\d]{{0,20}}?(?:{_THING}\w*\W{{0,4}}(\d[\d ]*)|(\d[\d ]*)\s*{_THING})", re.I)

SYN = {
    "цена": "цена стоимость прайс price cost тариф", "сумма": "сумма итог amount total sum",
    "количество": "количество кол колво кол-во остаток шт qty quantity count штук", "дата": "дата date день число",
    "название": "название первая заголовок наименование товар имя позиция name title product item продукт услуга",
    "артикул": "артикул арт sku код code id номер № vendor", "телефон": "телефон тел phone mobile", "почта": "почта email e-mail mail",
    "ссылка": "ссылка url link сайт", "скидка": "скидка discount", "статус": "статус состояние status наличие",
    "срок": "срок deadline до окончание end", "начало": "начало старт start с", "город": "город city", "адрес": "адрес address",
    "поставщик": "поставщик supplier vendor продавец", "клиент": "клиент заказчик customer client покупатель",
}
CANON = {w: k for k, ws in SYN.items() for w in ws.split()}
_STOP = {"в", "на", "за", "по", "и", "с", "из", "от", "the", "of", "per", "руб", "rub", "usd", "eur", "₽", "all", "все"}


def words(s: str) -> list[str]:
    return [w for w in re.findall(r"[a-zа-яё0-9№₽$€]+(?:-[a-zа-яё]+)?", s.lower().replace("ё", "е"))]


def stem(w: str) -> str:
    return re.sub(r"(?:ями|ами|ия|ии|ию|ией|ого|ему|ому|ыми|ими|ов|ев|ей|ой|ый|ий|ая|ое|ые|ие|ам|ям|ах|ях|ом|ем|а|я|ы|и|у|ю|е|о|ь|s)$", "", w) if len(w) > 3 else w


_CANON_STEM = {stem(w): k for w, k in CANON.items()}


def concept(w: str) -> str:
    return CANON.get(w) or _CANON_STEM.get(stem(w)) or ""


@lru_cache(maxsize=20_000)
def name_sim(a: str, b: str) -> float:
    """Похожесть названий 0…1: точное, общие слова и смысл, затем буквы."""
    if not a or not b:
        return 0.0
    wa, wb = words(a), words(b)
    if wa == wb:
        return 1.0
    sa, sb = {stem(w) for w in wa} - _STOP, {stem(w) for w in wb} - _STOP
    if sa and sb:
        if sa == sb:
            return .97
        inter = len(sa & sb)
        ca, cb = {concept(w) for w in wa} - {""}, {concept(w) for w in wb} - {""}
        lex = .9 * inter / max(len(sa), len(sb)) if inter else 0.0
        sem = .8 * len(ca & cb) / max(len(ca), len(cb)) if ca & cb else 0.0
        if lex or sem:
            return max(lex, sem) + (.05 if lex and sem else 0)
    r = SequenceMatcher(None, " ".join(wa), " ".join(wb)).ratio()
    return .7 * r if r > .75 else 0.0


# ── Вид сетки: поворот, шапка, учёт строк ───────────────────────────────────

class View:
    """Сетка «строка = запись». Умеет вернуть исходный адрес любой ячейки."""

    def __init__(self, grid: dict[str, Any], index: int, flip: bool = False, head: int | None = None):
        self.grid, self.index, self.flip = grid, index, flip
        rows = grid["rows"]
        self.rows = [list(c) for c in zip(*rows)] if flip else rows
        self.width = max((len(r) for r in self.rows), default=0)
        self.head = head
        self.note: list[str] = []
        if "head" in grid and not flip:
            self.head = -1
            self.names = list(grid["head"])
            self.kinds = ["data"] * len(self.rows)
            return
        self.names, start = self._names()
        self.kinds = self._account(start)

    def at(self, r: int, c: int) -> list[int]:
        return [self.index, c, r] if self.flip else [self.index, r, c]

    def data(self) -> list[int]:
        return [i for i, k in enumerate(self.kinds) if k == "data"]

    def head_cell(self, c: int) -> str:
        """Шапка колонки как в источнике, без приклеенного верхнего этажа."""
        if self.head is None:
            return ""
        return self.grid["head"][c] if self.head < 0 else self.rows[self.head][c]

    def column(self, c: int, limit: int | None = None) -> list[str]:
        out = []
        for i in self.data():
            out.append(self.rows[i][c])
            if limit and len(out) >= limit:
                break
        return out

    def _names(self) -> tuple[list[str], int]:
        if self.head is None:
            return [""] * self.width, 0
        top = self.rows[self.head]
        names = [c.strip() for c in top]
        if self.head:                         # двухэтажная шапка: «Цена» над «опт | розница»
            up = [c.strip() for c in self.rows[self.head - 1]]
            filled = [i for i, c in enumerate(up) if c]
            if len(filled) >= 2 and len(filled) < self.width and all(not _numberish(c) for c in up if c):
                last = ""
                for i in range(self.width):
                    last = up[i] or last
                    if last and last != names[i] and (up[i] or names[i]):
                        names[i] = f"{last} {names[i]}".strip()
        return names, self.head + 1

    def _account(self, start: int) -> list[str]:
        top = [c.strip().lower() for c in self.rows[self.head]] if self.head is not None else None
        kinds = []
        for i, r in enumerate(self.rows):
            full = [c for c in r if c.strip()]
            if i < start:
                kinds.append("head" if i == self.head else "title" if full else "blank")
            elif not full:
                kinds.append("blank")
            elif top and [c.strip().lower() for c in r] == top:
                kinds.append("repeat")
            elif TOTAL_RE.match(full[0]) or COUNT_RE.search(full[0]):
                kinds.append("total")
            elif self.width >= 3 and len(full) == 1 and not _numberish(full[0]):
                kinds.append("section")
            else:
                kinds.append("data")
        return kinds


KIND_RU = {"data": "записи", "head": "шапка", "title": "текст над таблицей", "blank": "пустые строки", "repeat": "повтор шапки",
           "total": "итоги", "section": "заголовки разделов"}


def unit_of(name: str) -> tuple[str, int]:
    """Единица из шапки: «Цена, тыс. руб.» → (RUB, 3). Пусто — в шапке её нет."""
    ws = re.findall(r"[a-zа-яё]+|[₽$€₸₴£¥%]", name.lower())
    cur = next((vl.CURRENCY[w] for w in ws if w in vl.CURRENCY and w != "ton"), "")
    power = next((vl.SCALE[w] for w in ws if w in vl.SCALE and w not in ("k", "к")), 0)
    return cur, power


def _numberish(s: str) -> bool:
    return bool(vl.readings("money", s) or vl.readings("percent", s) or vl.readings("date", s))


def _shape(s: str) -> str:
    """Грубый вид значения: для сравнения шапки с тем, что под ней."""
    if vl.blank(s):
        return ""
    if vl.readings("date", s):
        return "d"
    if vl.readings("money", s) or vl.readings("percent", s):
        return "n"
    return "t" if len(s) > 25 or " " in s.strip() else "w"


def _head_score(rows: list[list[str]], h: int | None, width: int) -> float:
    """Насколько строка h похожа на шапку того, что ниже, и насколько ровны сами колонки."""
    body = [r for r in rows[(h + 1 if h is not None else 0):][:40] if any(c.strip() for c in r)]
    if not body or width < 2:
        return -9.0
    even = contrast = 0.0
    for c in range(width):
        sh = [x for r in body if (x := _shape(r[c]))]
        if not sh:
            continue
        top = max(set(sh), key=sh.count)
        even += sh.count(top) / len(sh)
        if h is not None:
            own = _shape(rows[h][c])
            if own in ("d", "n"):
                contrast -= 1.0              # число в шапке — это данные
            elif own and top in ("d", "n"):
                contrast += 1.0
    score = even / width
    if h is None:
        return score
    head = [c.strip() for c in rows[h]]
    full = [c for c in head if c]
    if len(full) < max(2, width * .5):
        return -9.0
    uniq = len({c.lower() for c in full}) / len(full)
    known = sum(1 for c in full if any(concept(w) for w in words(c))) / len(full)
    long = sum(1 for c in full if len(c) > 45) / len(full)
    return score + 1.2 * contrast / width + .8 * known + .4 * (uniq - 1) + .3 * len(full) / width - .6 * long - .02 * h - .15


def layouts(grid: dict[str, Any], index: int) -> list[tuple[float, View]]:
    """Гипотезы о раскладке, лучшие первыми."""
    if "head" in grid:
        return [(9.0, View(grid, index))]
    out = []
    rows = grid["rows"]
    width = len(rows[0])
    for flip in (False, True):
        if flip and not (2 <= len(rows) <= vl_cols and width >= 3):
            continue
        rr = [list(c) for c in zip(*rows)] if flip else rows
        w = len(rr[0])
        for h in [None, *range(min(12, len(rr) - 1))]:
            s = _head_score(rr, h, w)
            if s > -9:
                out.append((s - (.35 if flip else 0), flip, h))
    out.sort(key=lambda x: -x[0])
    if not out:
        return [(0.0, View(grid, index, head=None))]
    return [(s, View(grid, index, flip, h)) for s, flip, h in out[:3]]


vl_cols = 80


# ── Профиль колонки и сходство ──────────────────────────────────────────────

def profile(raws: list[str]) -> dict[str, Any]:
    vals = [v for v in raws if not vl.blank(v)]
    n = len(vals)
    if not n:
        return {"n": 0}
    typ, share = vl.guess_type(vals[:SAMPLE])
    p: dict[str, Any] = {"n": n, "type": typ, "share": round(share, 3), "fill": round(n / max(1, len(raws)), 3),
                         "uniq": round(len(set(vals)) / n, 3), "len": round(sum(map(len, vals)) / n, 2),
                         "digits": round(sum(sum(ch.isdigit() for ch in v) for v in vals) / max(1, sum(map(len, vals))), 3)}
    if typ in vl.NUMERIC:
        nums = sorted(abs(float(next(iter(r.values()))[0])) for v in vals[:SAMPLE] if (r := vl.readings(typ, v)))
        if nums:
            p["num"] = [round(nums[int(q * (len(nums) - 1))], 4) for q in (.1, .5, .9)]
            p["whole"] = round(sum(x == int(x) for x in nums) / len(nums), 3)
    if len(set(vals)) <= 30:
        p["vocab"] = sorted({" ".join(v.lower().split()) for v in vals})[:30]
    return p


def _lg(x: float) -> float:
    from math import log10
    return log10(x + 1)


def profile_sim(a: dict[str, Any], b: dict[str, Any]) -> float:
    """Похожи ли колонки по содержимому, −1…1, без названий."""
    if not a.get("n") or not b.get("n"):
        return 0.0
    ta, tb = a["type"], b["type"]
    if ta != tb and not {ta, tb} <= set(vl.NUMERIC):
        return -1.0 if "text" not in (ta, tb) else -.6
    s = .25 if ta == tb else 0.0
    if "num" in a and "num" in b:
        d = median(abs(_lg(x) - _lg(y)) for x, y in zip(a["num"], b["num"]))
        s += .45 * max(-1.0, 1 - 1.5 * d) + .2 * (1 - 2 * abs(a["whole"] - b["whole"]))
    else:
        s += .25 * (1 - min(1, abs(a["len"] - b["len"]) / max(4, a["len"], b["len"])) * 2)
        s += .2 * (1 - 3 * abs(a["digits"] - b["digits"]))
        if a.get("vocab") and b.get("vocab"):
            va, vb = set(a["vocab"]), set(b["vocab"])
            s += .5 * (2 * len(va & vb) / min(len(va), len(vb)) - .5)
    s += .1 * (1 - 2 * abs(a["uniq"] - b["uniq"]))
    return max(-1.0, min(1.0, s))


def type_fit(typ: str, raws: list[str]) -> float:
    """Доля заполненных ячеек, которые читаются как тип."""
    vals = [v for v in raws if not vl.blank(v)][:SAMPLE]
    if not vals:
        return 0.0
    return sum(1 for v in vals if vl.readings(typ, v)) / len(vals)


# ── Назначение полей колонкам ───────────────────────────────────────────────

def solve(w: list[list[float]]) -> tuple[float, list[int]]:
    """Максимум суммы весов: поле → своя колонка (венгерский алгоритм, полей не больше, чем колонок)."""
    n, m = len(w), len(w[0]) if w else 0
    INF = float("inf")
    u, v, p, way = [0.0] * (n + 1), [0.0] * (m + 1), [0] * (m + 1), [0] * (m + 1)
    for i in range(1, n + 1):
        p[0], j0 = i, 0
        minv, used = [INF] * (m + 1), [False] * (m + 1)
        while True:
            used[j0] = True
            i0, delta, j1 = p[j0], INF, 0
            for j in range(1, m + 1):
                if not used[j]:
                    cur = -w[i0 - 1][j - 1] - u[i0] - v[j]
                    if cur < minv[j]:
                        minv[j], way[j] = cur, j0
                    if minv[j] < delta:
                        delta, j1 = minv[j], j
            for j in range(m + 1):
                if used[j]:
                    u[p[j]] += delta
                    v[j] -= delta
                else:
                    minv[j] -= delta
            j0 = j1
            if not p[j0]:
                break
        while j0:
            p[j0] = p[way[j0]]
            j0 = way[j0]
    ans = [-1] * n
    for j in range(1, m + 1):
        if p[j]:
            ans[p[j] - 1] = j - 1
    return sum(w[i][ans[i]] for i in range(n)), ans


NONE_AT = .55          # колонка хуже этого веса — «в материале нет такого поля»
MARGIN_WEAK = .65
MARGIN = .35           # запас меньше — спросить человека


def doubtful(x: dict[str, Any]) -> bool:
    """Мал ли запас. Без названия и связи у колонки остаётся лишь похожесть
    содержимого, а у похожих величин она шумит, — запас нужен больше."""
    firm = any(w.startswith(("название", "связь", "вы указали")) for w in x["why"])
    return x["margin"] < (MARGIN if firm else MARGIN_WEAK)


def numbers(raws: list[str], power: int = 0) -> list[Decimal | None]:
    """Числа колонки для проверки связей: прочтение, которое колонка не опровергла."""
    sv = vl.survivors("money", raws)
    alive = sv["alive"] or ["comma", "point"]
    out = []
    for v in raws:
        r = vl.readings("money", v.rstrip("%"))
        d = next((iv.dec(r[n][0]) for n in alive if n in r), None)
        out.append(d.scaleb(power) if d is not None and power else d)
    return out


def match(view: View, fields: list[dict[str, Any]], invs: list[dict[str, Any]] | None = None,
          use: tuple[str, ...] = ("name", "type", "profile", "links")) -> dict[str, dict[str, Any]]:
    """Поле → {col|None, why, margin, other}. `use` отключает улики — для опытов."""
    cols = [view.column(c, SAMPLE) for c in range(view.width)]
    profs = [profile(c) for c in cols]
    m = view.width
    W: list[list[float]] = []
    why: list[list[list[str]]] = []
    fits: dict[tuple[str, int], float] = {}
    for f in fields:
        row, ww = [], []
        for c in range(m):
            s, y = 0.0, []
            if not profs[c].get("n"):
                row.append(-3.0)
                ww.append([])
                continue
            if "name" in use and view.names[c]:
                best = max(((name_sim(h, view.names[c]) * (1 if i else .97), h) for i, h in enumerate([f["title"], *f.get("hints", [])])))
                s += 1.6 * best[0]
                if best[0] >= .5:
                    y.append(f"название «{view.names[c]}»")
            if "type" in use:
                fit = fits.get((f["type"], c))
                if fit is None:
                    fit = fits[f["type"], c] = type_fit(f["type"], cols[c])
                if f["type"] in ("text", "code"):
                    # Текстом читается всё; для текста довод — что колонка НЕ число и не дата.
                    fit = 1.0 if profs[c]["type"] == "text" else .55 if f["type"] == "code" else .3
                    s += .35 * (fit - .5) * 2
                else:
                    s += .7 * (fit - .5) * 2
                    if fit >= .85:
                        y.append(f"{vl.TYPES[f['type']]} в {round(fit * 100)} % ячеек")
            if "profile" in use and f.get("profile", {}).get("n"):
                ps = profile_sim(f["profile"], profs[c])
                s += .9 * ps
                if ps > .5:
                    y.append("содержимое похоже на образец")
            row.append(s)
            ww.append(y)
        W.append(row)
        why.append(ww)
    if "links" in use and invs:
        _links(view, fields, invs, cols, profs, W, why)
    n = len(fields)
    # У каждого поля есть своя запасная «колонки нет»: отсутствие — тоже ответ.
    big = [r + [NONE_AT if i == j else -50.0 for j in range(n)] for i, r in enumerate(W)]
    total, ans = solve(big)
    out = {}
    for i, f in enumerate(fields):
        c = ans[i]
        alt = [r[:] for r in big]
        alt[i][c] = -100.0
        t2, a2 = solve(alt)
        o = a2[i]
        out[f["id"]] = {"col": c if c < m else None, "why": why[i][c] if c < m else [], "margin": round(total - t2, 3),
                        "other": o if o < m else None, "score": round(big[i][c], 3)}
    return out


def _links(view: View, fields: list[dict[str, Any]], invs: list[dict[str, Any]], cols: list[list[str]],
           profs: list[dict[str, Any]], W: list[list[float]], why: list[list[list[str]]]) -> None:
    """Связи образца ищутся среди колонок материала заново; нашлась одна — это улика."""
    pos = {f["id"]: i for i, f in enumerate(fields)}
    num = [c for c in range(view.width) if profs[c].get("type") in vl.NUMERIC][:iv.MAX_NUM]
    if len(num) < 3:
        return
    data = {str(c): numbers(cols[c], unit_of(view.head_cell(c))[1]) for c in num}
    pct = {str(c) for c in num if profs[c]["type"] == "percent" or max(profs[c].get("num", [999])) <= 100}
    found = iv.mine(data, pct)
    for inv in invs:
        if any(inv[k] not in pos for k in "abc"):
            continue
        same = [x for x in found if x["op"] == inv["op"]]
        if not same or len({x["c"] for x in same}) != 1 or len({frozenset((x["a"], x["b"])) for x in same}) != 1:
            continue                          # связь не найдена или подходит нескольким тройкам — улики нет
        x = same[0]
        ordered = inv["op"] == "off"
        roles = [("c", (x["c"],)), ("a", (x["a"],) if ordered else (x["a"], x["b"])), ("b", (x["b"],) if ordered else (x["a"], x["b"]))]
        for role, where in roles:
            i = pos[inv[role]]
            for c in num:
                W[i][c] += 1.2 if str(c) in where else -.6
            for c in where:
                why[i][int(c)].append("связь %s" % iv.text(inv, {f["id"]: f["title"] for f in fields}))
