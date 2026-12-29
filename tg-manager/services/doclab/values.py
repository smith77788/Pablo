"""Значение → все его допустимые прочтения.

Обычный разборщик выбирает одно прочтение («03/04» — третье апреля) и молчит о
том, что было второе. Здесь у типа есть несколько именованных прочтений;
колонка опровергает те, что ей противоречат. Если выжило больше одного и они
дают РАЗНЫЕ значения, это неоднозначность, а не повод угадывать.
"""
from __future__ import annotations

import re
from datetime import date
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from typing import Any, Callable, Iterable

TYPES = {"text": "текст", "number": "число", "money": "деньги", "percent": "процент", "date": "дата",
         "bool": "да/нет", "email": "почта", "phone": "телефон", "url": "ссылка", "code": "код"}
NUMERIC = ("number", "money", "percent")

# «Значение неизвестно» — это сообщение источника, а не пропуск.
UNKNOWN = {"н/д", "нд", "нет данных", "n/a", "na", "неизвестно", "не указано", "не указан", "не указана", "уточняется",
           "уточнить", "по запросу", "tbd", "unknown", "null", "none", "?", "??", "#н/д", "#n/a"}
DASHES = {"-", "–", "—", "--", "---"}

CURRENCY = {"₽": "RUB", "руб": "RUB", "рублей": "RUB", "рубля": "RUB", "рубль": "RUB", "р": "RUB", "rub": "RUB", "rur": "RUB",
            "$": "USD", "usd": "USD", "долл": "USD", "долларов": "USD", "€": "EUR", "eur": "EUR", "евро": "EUR",
            "₸": "KZT", "kzt": "KZT", "тенге": "KZT", "тг": "KZT", "₴": "UAH", "uah": "UAH", "грн": "UAH",
            "byn": "BYN", "бел.руб": "BYN", "£": "GBP", "gbp": "GBP", "¥": "CNY", "cny": "CNY", "юаней": "CNY",
            "usdt": "USDT", "ton": "TON"}
SCALE = {"тыс": 3, "тысяч": 3, "тысячи": 3, "k": 3, "к": 3, "млн": 6, "миллионов": 6, "млрд": 9}
MONTHS = {m: i for i, ms in enumerate((
    ("янв", "jan"), ("фев", "feb"), ("мар", "mar"), ("апр", "apr"), ("май", "мая", "may"), ("июн", "jun"), ("июл", "jul"),
    ("авг", "aug"), ("сен", "sep"), ("окт", "oct"), ("ноя", "nov"), ("дек", "dec")), 1) for m in ms}

_SP = "\u00a0\u202f\u2009\u2007 "
_CUR = "|".join(sorted((re.escape(c) for c in CURRENCY), key=len, reverse=True))
_SCL = "|".join(sorted(SCALE, key=len, reverse=True))
_NUM = rf"[+\-−]?\d[\d.,'’{_SP}]*\d|[+\-−]?\d"
_AMOUNT_RE = re.compile(
    rf"^(?P<c1>{_CUR})?\.?[{_SP}]*(?P<n>{_NUM})[{_SP}]*(?:(?P<s>{_SCL})\b\.?)?[{_SP}]*(?P<c2>{_CUR})?\.?$", re.I)
_SCI_RE = re.compile(r"^[+\-]?\d(?:\.\d{1,25})?e[+\-]?\d{1,2}$", re.I)
_NUMDATE_RE = re.compile(r"^(\d{1,4})[./\-](\d{1,2})[./\-](\d{2,4})(?:г\.?|[ T,]+\d{1,2}:\d{2}.*)?$")
_TXTDATE_RE = re.compile(r"^(\d{1,2})[\s.\-]+([a-zа-яё]{3,9})\.?[\s,.\-]+(\d{4})(?:\s*(?:г\.?|года))?$", re.I)
_TXTDATE_US_RE = re.compile(r"^([a-z]{3,9})\.?\s+(\d{1,2}),?\s+(\d{4})$", re.I)

Read = tuple[str, str]                       # (каноническое значение, единица)


def blank(raw: str) -> str:
    """'' — есть значение, 'empty' — пусто, 'unknown' — источник сам говорит «неизвестно»."""
    s = raw.strip().lower().rstrip(".")
    if not s or s in DASHES:
        return "empty"
    return "unknown" if s in UNKNOWN else ""


def _dec(d: Decimal) -> str:
    s = format(d.normalize(), "f")
    return "0" if s in ("-0", "") else s


def _digits(n: str, dec: str) -> Decimal | None:
    """Число при известном дробном знаке. Группы разрядов обязаны быть по три."""
    if sum(ch.isdigit() for ch in n) > 25:   # Decimal округлил бы молча: длинный номер — это код, а не число
        return None
    s = n.replace("−", "-")
    sign = -1 if s.startswith("-") else 1
    s = s.lstrip("+-").strip()
    group = "." if dec == "," else ","
    whole, _, frac = s.partition(dec)
    if dec in frac or (frac and not frac.isdigit()) or s.endswith(dec):
        return None
    seps = {c for c in whole if not c.isdigit()}
    seps = {" " if c in _SP else c for c in seps}
    if len(seps) > 1 or not seps <= {group, " ", "'", "’"}:
        return None
    if seps:
        parts = re.split(rf"[{re.escape(group)}'’{_SP}]", whole)
        if not (1 <= len(parts[0]) <= 3 and all(len(p) == 3 for p in parts[1:])):
            return None
        whole = "".join(parts)
    try:
        return sign * Decimal(whole + ("." + frac if frac else ""))
    except InvalidOperation:
        return None


def _amount(raw: str, dec: str, kind: str) -> Read | None:
    s = raw.strip()
    if kind == "percent":
        s = s.rstrip("%").strip()
    if _SCI_RE.match(s) and kind != "percent":   # 6.8e+00 из машинной выгрузки: разночтений нет
        return _dec(Decimal(s)), ""
    m = _AMOUNT_RE.match(s)
    if not m:
        return None
    cur = (m["c1"] or m["c2"] or "").lower()
    if kind != "money" and (cur or (kind == "percent" and m["s"])):
        return None
    d = _digits(m["n"], dec)
    if d is None:
        return None
    if m["s"]:
        d *= Decimal(10) ** SCALE[m["s"].lower()]
    return _dec(d), ("%" if kind == "percent" else CURRENCY.get(cur, ""))


def _ymd(y: int, m: int, d: int) -> Read | None:
    try:
        return date(y + 2000 if y < 70 else y + 1900 if y < 100 else y, m, d).isoformat(), ""
    except ValueError:
        return None


def _date(raw: str, order: str) -> Read | None:
    s = raw.strip()
    m = _NUMDATE_RE.match(s)
    if m:
        a, b, c = m.groups()
        if len(a) == 4:                      # 2026-04-03 читается одинаково при любом порядке
            return _ymd(int(a), int(b), int(c)) if len(c) <= 2 else None
        if len(a) == 3 or len(c) == 3:
            return None
        return _ymd(int(c), int(b), int(a)) if order == "dmy" else _ymd(int(c), int(a), int(b))
    m = _TXTDATE_RE.match(s)
    if m:
        mon = MONTHS.get(m[2][:3].lower())
        return _ymd(int(m[3]), mon, int(m[1])) if mon else None
    m = _TXTDATE_US_RE.match(s)
    if m:
        mon = MONTHS.get(m[1][:3].lower())
        return _ymd(int(m[3]), mon, int(m[2])) if mon else None
    return None


def _bool(raw: str) -> Read | None:
    s = raw.strip().lower()
    if s in ("да", "yes", "true", "1", "+", "есть", "в наличии", "✅", "✓"):
        return "да", ""
    if s in ("нет", "no", "false", "0", "отсутствует", "нет в наличии", "❌"):
        return "нет", ""
    return None


def _email(raw: str) -> Read | None:
    s = raw.strip().lower()
    return (s, "") if re.fullmatch(r"[^@\s,;]+@[^@\s,;]+\.[a-zа-я]{2,}", s) else None


def _phone(raw: str) -> Read | None:
    s = raw.strip()
    if not re.fullmatch(rf"\+?[\d()\-.{_SP}]+", s):
        return None
    d = re.sub(r"\D", "", s)
    if len(d) == 11 and d[0] == "8" and not s.startswith("+"):
        d = "7" + d[1:]
    return ("+" + d, "") if 10 <= len(d) <= 15 else None


def _url(raw: str) -> Read | None:
    s = raw.strip()
    return (s, "") if re.fullmatch(r"(?:https?://|t\.me/|www\.)\S+", s, re.I) else None


def _text(raw: str) -> Read | None:
    s = " ".join(raw.split())
    return (s, "") if s else None


def _code(raw: str) -> Read | None:
    s = "".join(raw.split()).upper()
    return (s, "") if s else None


# Тип → {прочтение: функция}. Порядок — порядок показа, а не приоритет.
READERS: dict[str, dict[str, Callable[[str], Read | None]]] = {
    "text": {"text": _text}, "code": {"code": _code}, "bool": {"bool": _bool}, "email": {"email": _email},
    "phone": {"phone": _phone}, "url": {"url": _url},
    "date": {"dmy": lambda s: _date(s, "dmy"), "mdy": lambda s: _date(s, "mdy")},
    **{t: {"comma": (lambda s, t=t: _amount(s, ",", t)), "point": (lambda s, t=t: _amount(s, ".", t))} for t in NUMERIC},
}
READING_RU = {"dmy": "сначала день, потом месяц", "mdy": "сначала месяц, потом день", "comma": "запятая отделяет дробную часть",
              "point": "точка отделяет дробную часть"}


@lru_cache(maxsize=60_000)
def readings(typ: str, raw: str) -> dict[str, Read]:
    """Прочтение → значение; невозможные прочтения не возвращаются. Ответ общий — не менять."""
    out = {}
    for name, fn in READERS[typ].items():
        r = fn(raw)
        if r is not None:
            out[name] = r
    return out


def survivors(typ: str, raws: Iterable[str]) -> dict[str, Any]:
    """Какие прочтения не опровергнуты колонкой.

    Прочтение опровергает ячейка, которую понимает другое, а это — нет. Если
    опровергнуты все (в колонке смешаны форматы), выживших нет: такие ячейки
    решаются поодиночке, и двусмысленные остаются вопросом.
    `split` — ячейки, на которых выжившие расходятся: только о них есть смысл спрашивать."""
    names = list(READERS[typ])
    if len(names) == 1:
        return {"alive": names, "against": {}, "split": []}
    against: dict[str, str] = {}
    cells = [(raw, readings(typ, raw)) for raw in dict.fromkeys(raws) if not blank(raw)]
    for raw, r in cells:
        if r:
            for n in names:
                if n not in r:
                    against.setdefault(n, raw)
    alive = [n for n in names if n not in against]
    split = [raw for raw, r in cells if len({r[n] for n in (alive or names) if n in r}) > 1]
    return {"alive": alive, "against": against, "split": split}


def guess_type(raws: list[str]) -> tuple[str, float]:
    """Самый узкий тип, который понимает не меньше 85 % заполненных ячеек."""
    vals = [v for v in raws if not blank(v)]
    if not vals:
        return "text", 0.0
    share = {}
    for t in ("url", "email", "date", "percent", "money", "number", "phone", "bool"):
        if t == "percent":
            n = sum(1 for v in vals if "%" in v and readings(t, v))
        elif t == "money":
            n = sum(1 for v in vals if (r := readings(t, v)) and any(x[1] for x in r.values()))
        elif t == "phone":
            n = sum(1 for v in vals if v.strip().startswith(("+", "8", "7")) and len(re.sub(r"\D", "", v)) >= 11 and readings(t, v))
        elif t == "bool":
            n = sum(1 for v in vals if not v.strip().isdigit() and readings(t, v))
        else:
            n = sum(1 for v in vals if readings(t, v))
        share[t] = n / len(vals)
    if share["phone"] >= .85:
        return "phone", share["phone"]
    for t in ("url", "email", "date", "percent", "money", "number", "bool"):
        if share[t] >= .85:
            return t, share[t]
    return "text", 1.0
