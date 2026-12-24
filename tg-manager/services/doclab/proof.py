"""Независимая проверка доказательства.

Проверяющий не доверяет извлечению: он сам пересчитывает отпечаток слоя, сам
читает ячейку по адресу и сам получает значение из текста. Читатель здесь
написан отдельно от services.doclab.values и ничего оттуда не берёт: общая
ошибка в одном разборщике иначе подтверждала бы сама себя (разнобой двух
читателей ловит tests/test_doclab_core.py).
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
from fractions import Fraction
from typing import Any

_MONTH = ["янв jan", "фев feb", "мар mar", "апр apr", "мая май may", "июн jun", "июл jul", "авг aug", "сен sep", "окт oct", "ноя nov", "дек dec"]
_UNIT = {"RUB": "₽ руб рублей рубля рубль р rub rur", "USD": "$ usd долл долларов", "EUR": "€ eur евро", "KZT": "₸ kzt тенге тг",
         "UAH": "₴ uah грн", "BYN": "byn бел.руб", "GBP": "£ gbp", "CNY": "¥ cny юаней", "USDT": "usdt", "TON": "ton"}
_POW = {"тыс": 3, "тысяч": 3, "тысячи": 3, "k": 3, "к": 3, "млн": 6, "миллионов": 6, "млрд": 9}


def _num(s: str, point: str) -> Fraction | None:
    """Число справа налево: дробная часть, затем группы ровно по три цифры."""
    neg = s[:1] in "-−"
    s = s[1:] if s[:1] in "+-−" else s
    head, dot, tail = s.partition(point)
    if (dot and not tail.isdecimal()) or not head:
        return None
    groups, cur, marks = [], "", set()
    for ch in head:
        if ch.isdecimal():
            cur += ch
        else:
            marks.add(" " if ch.isspace() else ch)
            groups.append(cur)
            cur = ""
    groups.append(cur)
    if marks - {" ", "'", "’", "," if point == "." else "."} or len(marks) > 1:
        return None
    if len(groups) > 1 and (not 1 <= len(groups[0]) <= 3 or any(len(g) != 3 for g in groups[1:])):
        return None
    n = Fraction(int("".join(groups))) + (Fraction(int(tail), 10 ** len(tail)) if dot else 0)
    return -n if neg else n


def _money(raw: str, reading: str, typ: str) -> tuple[Fraction, str] | None:
    s = raw.strip()
    if typ == "percent":
        s = s.rstrip("%").strip()
    man, e, power = s.lower().partition("e")
    if e and typ != "percent" and power.lstrip("+-").isdecimal() and man.lstrip("+-").replace(".", "", 1).isdecimal():
        return Fraction(man) * Fraction(10) ** int(power), ""
    idx = [i for i, ch in enumerate(s) if ch.isdecimal()]
    if not idx:
        return None
    a, b = idx[0], idx[-1] + 1
    if a and s[a - 1] in "+-−":
        a -= 1
    left, right = s[:a].strip().rstrip(".").lower(), s[b:].strip().rstrip(".").lower()
    n = _num(s[a:b], "," if reading == "comma" else ".")
    if n is None:
        return None
    if right:
        w = right.replace("\u00a0", " ").split(" ", 1)
        w[0] = w[0].rstrip(".")
        if w[0] in _POW:
            n *= 10 ** _POW[w[0]]
            right = w[1].strip() if len(w) > 1 else ""
    if left and right:
        return None
    unit = next((k for k, ws in _UNIT.items() if (left or right) in ws.split()), None) if left or right else ""
    if unit is None:
        return None
    return n, "%" if typ == "percent" else unit


def _day(raw: str, reading: str) -> str | None:
    s = raw.strip().lower()
    cut = s.replace("t", " ", 1) if s[:4].isdecimal() else s
    first = cut.split(" ")[0].rstrip("г").rstrip(".")
    for ch in "./-":
        p = first.split(ch)
        if len(p) == 3 and all(x.isdecimal() for x in p):
            y, m, d = (p if len(p[0]) == 4 else (p[2], p[1], p[0]) if reading == "dmy" else (p[2], p[0], p[1]))
            yy = int(y)
            yy += 0 if len(y) == 4 else 2000 if yy < 70 else 1900
            return dt.date(yy, int(m), int(d)).isoformat()
    w = [x for x in s.replace(".", " ").replace(",", " ").replace("-", " ").split() if x not in ("г", "года")]
    if len(w) != 3:
        return None
    d, m = (w[0], w[1]) if w[0].isdecimal() else (w[1], w[0])
    mon = next((i for i, names in enumerate(_MONTH, 1) if any(m.startswith(n) for n in names.split())), 0)
    return dt.date(int(w[2]), mon, int(d)).isoformat()


def reread(typ: str, reading: str, raw: str) -> tuple[str | Fraction, str] | None:
    try:
        if typ in ("number", "money", "percent"):
            return _money(raw, reading, typ)
        if typ == "date":
            d = _day(raw, reading)
            return (d, "") if d else None
    except (ValueError, ZeroDivisionError):
        return None
    flat = " ".join(raw.split())
    if typ == "text":
        return flat, ""
    if typ == "code":
        return flat.replace(" ", "").upper(), ""
    if typ == "email":
        return flat.lower(), ""
    if typ == "url":
        return flat, ""
    if typ == "phone":
        d = "".join(ch for ch in raw if ch.isdecimal())
        return "+" + ("7" + d[1:] if len(d) == 11 and d[0] == "8" and "+" not in raw else d), ""
    if typ == "bool":
        return ("нет" if flat.lower() in ("нет", "no", "false", "0", "отсутствует", "нет в наличии", "❌") else "да"), ""
    return None


def _steps(p: dict[str, Any]) -> str:
    """Нормализация: шаги идут подряд от значения из источника и делают то, что заявлено."""
    cur = p["v"]
    for s in p.get("steps") or []:
        a, b, how = s["from"], s["to"], s["how"]
        want = {"lower": a.lower(), "upper": a.upper(), "digits": "".join(ch for ch in a if ch.isdecimal())}.get(how, b)
        if a != cur or b != want:
            return "нормализация не повторяется"
        if how == "nopunct" and [c for c in a if c.isalnum()] != [c for c in b if c.isalnum()]:
            return "нормализация потеряла буквы или цифры"
        cur = b
    return ""


def _head_unit(name: str, typ: str) -> tuple[str, int]:
    """Валюта и порядок («тыс.») из шапки колонки."""
    ws, cur = [], ""
    for ch in name.lower() + " ":
        if ch.isalpha():
            cur += ch
            continue
        ws += [cur] if cur else []
        ws += [ch] if ch in "₽$€₸₴£¥" else []
        cur = ""
    unit = next((k for w in ws for k, names in _UNIT.items() if w in names.split() and w != "ton"), "")
    return unit if typ == "money" else "", next((_POW[w] for w in ws if w in _POW and w not in "kк"), 0)


def layer_digest(layer: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(layer, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def check(layer: dict[str, Any], p: dict[str, Any], *, digest: str | None = None) -> str:
    """'' — доказательство верно, иначе причина. `digest` — уже посчитанный отпечаток этого слоя."""
    if (digest or layer_digest(layer)) != p["layer"]:
        return "материал изменился после извлечения"
    try:
        g = layer["grids"][p["at"][0]]
        r, c = p["at"][1], p["at"][2]
        if min(p["at"]) < 0:
            return "адрес вне материала"
        raw = g["rows"][r][c]
        if g["kind"] == "text":
            a, b = g["spans"][r][c]
            if layer["text"][a:b] != raw or p.get("span") != [a, b]:
                return "фрагмент текста не совпадает с адресом"
    except (IndexError, TypeError, KeyError):
        return "адрес вне материала"
    if hashlib.sha256("\x1f".join([str(r), *g["rows"][r]]).encode()).hexdigest()[:20] != p.get("row"):
        return "это другая строка источника"
    if raw != p["raw"]:
        return "в источнике по этому адресу другое"
    if p["status"] != "ok":
        return "" if not p["v"] else "у нерешённого значения не может быть ответа"
    got = reread(p["type"], p["reading"], raw)
    if got is None:
        return "значение не выводится из источника"
    v, u = got
    if "head_raw" in p and not u:
        h = p["head"]
        seen = g["head"][c] if h is None and g["kind"] == "text" else g["rows"][h[1]][h[2]] if h and h[0] == p["at"][0] else None
        if seen != p["head_raw"]:
            return "шапка в источнике другая"
        u, power = _head_unit(seen, p["type"])
        v *= 10 ** power
    same = v == Fraction(p["v"]) if isinstance(v, Fraction) else v == p["v"]
    if not same or u != p["u"]:
        return "из источника получается другое значение"
    return _steps(p)
