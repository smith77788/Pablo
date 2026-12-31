"""Материал → слой: сетки ячеек с адресами и текст со смещениями.

Слой — то, на что ссылаются доказательства. Он детерминирован и хранится
вместе с версией материала, поэтому «открыть исходный фрагмент» — это чтение
адреса, а не повторный поиск похожего текста. Формат файла определяет общий
services.document_reader; здесь добавляются адреса и структура публикаций.
"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from services import document_reader as dr
from services.doclab import LabError
from services.doclab import values as vl

MAX_BYTES = 15 * 1024 * 1024
MAX_ROWS = 10_000
MAX_COLS = 80
MAX_TEXT = 2_000_000
MAX_CELL = 4000

Grid = dict[str, Any]      # {name, kind: table|text, rows, head?, spans?}
Layer = dict[str, Any]     # {kind, grids, text}

# Повторы ограничены сверху: файл приходит извне, а неограниченный `[…]+` перед
# несостоявшимся окончанием на строке в 60 тысяч знаков считается минутами.
_PAIR_RE = re.compile(r"^[^\w#№]*(?P<k>[A-Za-zА-Яа-яЁё№#][\w №#%/().\-]{0,40}?)\s*(?::|\s[—–-]\s|=)\s*(?P<v>\S.*)$")
_CUE_RE = re.compile(r"([A-Za-zА-Яа-яЁё]{4,})[^\w\n]{0,3}$")
_INLINE = (
    ("date", re.compile(r"\b(?:\d{1,2}[./]\d{1,2}[./]\d{2,4}|\d{4}-\d{2}-\d{2}|\d{1,2} (?:янв|фев|мар|апр|ма[йя]|июн|июл|авг|сен|окт|ноя|дек)[а-я]* \d{4})\b", re.I)),
    ("money", re.compile(r"(?:[$€£₽]\s?\d[\d.,\u00a0\u202f ]{0,24}\d|[$€£₽]\s?\d|(?<!\d)\d[\d.,\u00a0\u202f ]{0,24}(?:\s?(?:тыс|млн)\.?)?\s?(?:₽|руб(?:лей|ля|ль)?\b|р\.|\$|€|₸|грн|тенге|USD|EUR|USDT|TON\b))", re.I)),
    ("percent", re.compile(r"(?<!\d)\d[\d.,]{0,24}\s?%")),
    ("phone", re.compile(r"(?<![\d+])(?:\+\d|8)[\d\-() ]{8,16}\d\b")),
    ("email", re.compile(r"(?<![\w.+-])[\w.+-]{1,64}@[\w-]{1,63}\.[\w.-]{0,100}\w")),
    ("url", re.compile(r"(?:https?://|t\.me/)[^\s)»\"]+", re.I)),
)
_INLINE_RU = {"date": "Дата", "money": "Сумма", "percent": "Процент", "phone": "Телефон", "email": "Почта", "url": "Ссылка"}
FIRST, WHOLE = "Первая строка", "Весь текст"


def digest(obj: Any) -> str:
    return hashlib.sha256(json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def row_digest(cells: list[str]) -> str:
    return hashlib.sha256("\x1f".join(cells).encode()).hexdigest()[:20]


def _table(name: str, rows: list[list[str]]) -> Grid | None:
    rows = [[str(c)[:MAX_CELL] for c in r[:MAX_COLS]] for r in rows]
    while rows and not any(c.strip() for c in rows[-1]):
        rows.pop()
    if not rows:
        return None
    if len(rows) > MAX_ROWS:
        raise LabError(f"В таблице больше {MAX_ROWS} строк — разделите файл на части")
    w = max(len(r) for r in rows)
    return {"name": name, "kind": "table", "rows": [r + [""] * (w - len(r)) for r in rows]}


# ── Текст → записи ──────────────────────────────────────────────────────────

def _lines(text: str) -> list[tuple[int, str]]:
    out, pos = [], 0
    for ln in text.split("\n"):
        out.append((pos, ln))
        pos += len(ln) + 1
    return out


def _pair(ln: str) -> tuple[str, int, int] | None:
    m = _PAIR_RE.match(ln)
    if not m or m["k"].lower() in ("http", "https") or len(m["k"].split()) > 5 or re.search(r"\d{3,}", m["k"]):
        return None
    return m["k"].strip(), m.start("v"), m.start("v") + len(m["v"].rstrip())


def text_grid(text: str, starts: list[int] | None = None, name: str = "Текст") -> Grid | None:
    """Текст → сетка: запись = строка, метка «Цена:» или значение в тексте = колонка.

    Границы записей не угадываются по числу строк: новая запись начинается
    там, где повторяется метка, или где следующий абзац повторяет метки
    текущего. `starts` — заранее известные границы (начала публикаций)."""
    lines = _lines(text)
    paras: list[list[tuple[int, str]]] = [[]]
    for pos, ln in lines:
        if starts is not None:
            if pos in starts and paras[-1]:
                paras.append([])
            if ln.strip():
                paras[-1].append((pos, ln))
        elif ln.strip():
            paras[-1].append((pos, ln))
        elif paras[-1]:
            paras.append([])
    paras = [p for p in paras if p]
    if not paras:
        return None
    keyed = sum(1 for p in paras for _, ln in p if _pair(ln))
    recs: list[list[tuple[int, str]]] = []
    seen: set[str] = set()
    for p in paras:
        labels = {k[0].lower() for _, ln in p if (k := _pair(ln))}
        if not recs or starts is not None or not keyed or labels & seen or (not labels and not seen):
            recs.append([])
            seen = set()
        free: list[tuple[int, str]] = []
        for pos, ln in p:
            k = _pair(ln)
            if k and starts is None and k[0].lower() in seen:
                # Свободные строки прямо перед повторившейся меткой — заголовок новой записи.
                moved = free if len(recs[-1]) > len(free) else []
                recs[-1] = recs[-1][:len(recs[-1]) - len(moved)]
                recs.append(list(moved))
                seen = set()
            recs[-1].append((pos, ln))
            free = [] if k else free + [(pos, ln)]
            if k:
                seen.add(k[0].lower())
    recs = [r for r in recs if r]

    raw: list[dict[str, tuple[int, int]]] = []
    names: dict[str, str] = {}
    cues: dict[str, int] = {}
    hits: list[list[tuple[str, str, int, int]]] = []
    for r in recs:
        cells: dict[str, tuple[int, int]] = {}
        found = []
        for pos, ln in r:
            k = _pair(ln)
            if k and k[0].lower() not in cells:
                names.setdefault(k[0].lower(), k[0])
                cells[k[0].lower()] = (pos + k[1], pos + k[2])
                continue
            taken: list[tuple[int, int]] = []
            for t, rx in _INLINE:
                for m in rx.finditer(ln, 0, MAX_CELL):
                    if any(m.start() < b and a < m.end() for a, b in taken):
                        continue
                    taken.append((m.start(), m.end()))
                    cue = _CUE_RE.search(ln[max(0, m.start() - 40):m.start()])
                    found.append((t, cue[1].lower() if cue else "", pos + m.start(), pos + m.end()))
        for cue in {f[0] + ":" + f[1] for f in found if f[1]}:
            cues[cue] = cues.get(cue, 0) + 1
        raw.append(cells)
        hits.append(sorted(found, key=lambda f: f[2]))
    need = max(2, len(recs) // 5)            # слово перед суммой — метка, только если оно повторяется
    for cells, found in zip(raw, hits):
        for t, cue, a, b in found:
            label = cue.capitalize() if cues.get(f"{t}:{cue}", 0) >= need else _INLINE_RU[t]
            n, key = 1, label.lower()
            while key in cells:
                n += 1
                key = f"{label.lower()} {n}"
            names.setdefault(key, label if n == 1 else f"{label} {n}")
            cells[key] = (a, b)
    common = [k for k in names if sum(k in c for c in raw) >= max(1, len(recs) // 50)][:MAX_COLS - 2]
    head = [FIRST, *(names[k] for k in common), WHOLE]
    rows, spans = [], []
    for r, cells in zip(recs[:MAX_ROWS], raw):
        a, b = r[0][0], r[-1][0] + len(r[-1][1])
        sp: list[list[int] | None] = [[a, a + len(r[0][1].rstrip())]]
        sp += [list(cells[k]) if k in cells else None for k in common]
        sp.append([a, min(b, a + MAX_CELL)])
        spans.append(sp)
        rows.append([text[s[0]:s[1]] if s else "" for s in sp])
    return {"name": name, "kind": "text", "head": head, "rows": rows, "spans": spans}


# ── Публикации ──────────────────────────────────────────────────────────────

def _flat(t: Any) -> str:
    """Текст сообщения в выгрузке Telegram: строка или список кусков с разметкой."""
    if isinstance(t, list):
        return "".join(_flat(x) for x in t)
    return str(t.get("text", "")) if isinstance(t, dict) else str(t or "")


def _telegram_export(obj: Any) -> Layer | None:
    msgs = obj.get("messages") if isinstance(obj, dict) else None
    if not isinstance(msgs, list) or not any(isinstance(m, dict) and "text" in m for m in msgs):
        return None
    parts, starts, pos = [], [], 0
    for m in msgs:
        body = _flat(m.get("text")).strip() if isinstance(m, dict) else ""
        if not body:
            continue
        chunk = f"Публикация: {m.get('id', '')}\nОпубликовано: {str(m.get('date', ''))[:10]}\n{body}\n\n"
        starts.append(pos)
        parts.append(chunk)
        pos += len(chunk)
        if pos > MAX_TEXT:
            raise LabError("Выгрузка слишком большая — выгрузите период покороче")
    text = "".join(parts)
    g = text_grid(text, starts, "Публикации")
    return {"kind": "publications", "grids": [g] if g else [], "text": text}


def read(filename: str, data: bytes) -> Layer:
    """Байты → слой. Причина отказа — по-русски."""
    if not data:
        raise LabError("Файл пустой")
    if len(data) > MAX_BYTES:
        raise LabError(f"Файл больше {MAX_BYTES // 1024 // 1024} МБ")
    try:
        k = dr.kind(filename, data)
        if k == "json":
            t = _telegram_export(json.loads(dr.decode_text(data)))
            if t:
                return _checked(t)
        if k == "zip":
            raise LabError("Архив не читаем целиком: загрузите нужные документы по одному, чтобы у каждого был свой источник")
        doc = dr.read_document(filename, data)
    except LabError:
        raise
    except dr.Unsupported as e:
        raise LabError(str(e)[:1].upper() + str(e)[1:]) from None
    except Exception:
        raise LabError("Файл не читается — возможно, он повреждён. Откройте его и сохраните заново") from None
    text = doc["text"].replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "")
    if k == "text" and (data[:2] == b"PK" or sum(ch < " " and ch not in "\n\t" for ch in text[:5000]) > len(text[:5000]) / 50):
        raise LabError("Это не текст и не таблица, либо файл повреждён. Откройте его и сохраните заново")
    tables = doc["tables"]
    if k == "text":
        rows = dr.csv_rows(text)
        wide = [len(r) for r in rows if any(r)]
        if len(wide) >= 2 and sorted(wide)[len(wide) // 2] >= 2 and _looks_table(rows, text):
            tables, text = [rows], ""
    grids = [g for i, t in enumerate(tables) if (g := _table(f"Таблица {i + 1}", t))]
    if len(text) > MAX_TEXT:
        raise LabError("Текст слишком большой — разделите файл на части")
    if text.strip() and (not grids or k in ("docx", "pdf", "odt", "rtf")):
        g = text_grid(text)
        if g:
            grids.append(g)
    elif k in ("html", "json"):
        text = ""
    return _checked({"kind": k, "grids": grids, "text": text})


def _looks_table(rows: list[list[str]], text: str) -> bool:
    """Запятые есть и в обычном тексте: таблица — когда ширина строк держится."""
    lens = [len(r) for r in rows if any(r)]
    top = max(set(lens), key=lens.count)
    pairs = sum(1 for ln in text.split("\n") if _pair(ln))
    return top >= 2 and lens.count(top) >= .6 * len(lens) and pairs < .6 * len(lens)


def _checked(layer: Layer) -> Layer:
    if not layer["grids"]:
        raise LabError("В файле не нашлось ни таблицы, ни текста. Если это скан, сначала распознайте его в текст")
    # Postgres не хранит нулевой символ в JSON, а одиночные суррогаты не кодируются.
    return json.loads(json.dumps(layer, ensure_ascii=False).replace("\\u0000", "").encode("utf-8", "replace"))


def fragment(layer: Layer, at: list[int], around: int = 160) -> dict[str, Any]:
    """Исходный фрагмент по адресу [сетка, строка, колонка] — то, что открывает человек."""
    g = layer["grids"][at[0]]
    r, c = at[1], at[2]
    if g["kind"] == "text":
        a, b = g["spans"][r][c]
        t = layer["text"]
        lo, hi = max(0, a - around), min(len(t), b + around)
        return {"kind": "text", "before": t[lo:a], "hit": t[a:b], "after": t[b:hi], "from": a, "to": b,
                "line": t.count("\n", 0, a) + 1}
    lo = max(0, r - 2)
    return {"kind": "table", "name": g["name"], "row": r + 1, "col": c + 1, "first_row": lo + 1,
            "rows": [x[:MAX_COLS] for x in g["rows"][lo:r + 3]], "r": r - lo, "c": c}


def cells(layer: Layer) -> int:
    return sum(1 for g in layer["grids"] for r in g["rows"] for c in r if not vl.blank(c))
