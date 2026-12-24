"""Описание словами → типизированная схема извлечения с объяснением каждого правила.

Компилятор не сочиняет: каждое слово запроса либо превратилось в поле, ключ
или условие, либо попало в `unclear` и показано владельцу. Поле привязывается к
материалу теми же уликами, что и при обработке, поэтому «почему эта колонка»
известно до запуска. Внешние модели не вызываются.
"""
from __future__ import annotations

import re
from decimal import Decimal
from typing import Any

from services.doclab import LabError
from services.doclab import engine as en
from services.doclab import invariants as iv
from services.doclab import source as src
from services.doclab import structure as st
from services.doclab import values as vl

MAX_GOAL = 1000
TYPE_WORDS = {
    "money": "цена стоимость сумма прайс бюджет зарплата оплата платеж тариф выручка долг price cost amount",
    "number": "количество остаток число кол вес площадь возраст qty quantity count просмотры объем",
    "date": "дата срок день дедлайн date deadline опубликовано начало конец", "percent": "процент скидка ставка доля комиссия discount",
    "email": "почта email e-mail", "phone": "телефон тел phone", "url": "ссылка сайт url link", "code": "артикул код sku инн штрихкод",
}
_TYPE_STEM = {st.stem(w): t for t, ws in TYPE_WORDS.items() for w in ws.split()}
_CONCEPT_TYPE = {"цена": "money", "сумма": "money", "количество": "number", "дата": "date", "скидка": "percent", "почта": "email",
                 "телефон": "phone", "ссылка": "url", "артикул": "code", "срок": "date", "начало": "date"}
_LEAD = re.compile(r"^(?:мне\s+)?(?:нужн[аыо]?|нужен|хочу|надо|вытащи(?:ть)?|извлеки|извлечь|собери|собрать|достань|достать|найди|найти|выпиши|получить|"
                   r"возьми|взять|покажи|сделай таблицу|таблиц[аеу])(?:\s+(?:мне|все|всё|из файла|из таблицы|из документа|из публикаций|из постов|с полями))*\s*:?\s*", re.I)
_KEY = re.compile(r"\b(?:по каждому|по каждой|для каждого|для каждой|каждого|каждой|ключ(?:ом)?(?: —| -|:)?|сопоставля\w+ по|сравни\w* по|различа\w+ по)\s+([\w-]+)", re.I)
_REQ = re.compile(r"\b(?:обязательн\w+)\b", re.I)
_COND = re.compile(r"^(?P<f>.*?)\s*(?P<op>не\s+меньше|не\s+больше|больше|меньше|дороже|дешевле|выше|ниже|от|до|>=|<=|>|<)\s*(?P<n>\d[\d \u00a0.,]*)(?P<rest>.*)$", re.I)
_OPS = {"больше": ">", "дороже": ">", "выше": ">", "меньше": "<", "дешевле": "<", "ниже": "<", "от": ">=", "до": "<=",
        "не меньше": ">=", "не больше": "<=", ">": ">", "<": "<", ">=": ">=", "<=": "<="}
_NOISE = {"и", "а", "также", "еще", "все", "всех", "их", "в", "на", "из", "с", "по", "для", "рублях", "руб", "штуках", "долларах", "евро", "где", "только",
          "каждого", "каждой", "что", "когда", "нужен", "нужна", "нужны", "нужно", "пожалуйста", "файла", "таблицы", "документа", "обязательно"}


def _fid(title: str, used: set[str]) -> str:
    base = re.sub(r"[^a-zа-я0-9]+", "_", title.lower().replace("ё", "е")).strip("_")[:24] or "pole"
    fid, n = base, 1
    while fid in used:
        n += 1
        fid = f"{base}_{n}"
    used.add(fid)
    return fid


def word_type(phrase: str) -> str:
    for w in st.words(phrase):
        t = _TYPE_STEM.get(st.stem(w)) or _CONCEPT_TYPE.get(st.concept(w))
        if t:
            return t
    return ""


def _phrases(text: str) -> list[str]:
    text = _LEAD.sub("", text.strip())
    parts = re.split(r"[;:\n•]+|,(?!\d)|\.(?=\s|$)|\s+и\s+(?!т\.)|\s+а также\s+", text)
    return [p.strip(" .:-—–") for p in parts if p.strip(" .:-—–")]


def _view(layer: src.Layer) -> st.View:
    """Сетка, на которой строится схема: где больше всего данных в лучшей раскладке."""
    best = None
    for i, g in enumerate(layer["grids"][:30]):
        s, v = st.layouts(g, i)[0]
        size = len(v.data()) * v.width
        if size and (best is None or size > best[0]):
            best = (size, v)
    if not best:
        raise LabError("В материале нет строк с данными")
    return best[1]


def _col_type(raws: list[str], hint: str) -> str:
    t, _ = vl.guess_type(raws)
    if hint and hint != t:
        # Слово запроса уточняет тип, только если ячейки с ним согласны.
        if hint == "code" and t in ("number", "text", "phone") or st.type_fit(hint, raws) >= .85 and t not in ("percent",):
            return hint
    return t


def compile_goal(text: str, layer: src.Layer) -> dict[str, Any]:
    """→ {fields, links, checks, goal, unclear, missing, explain}. Ничего не запускает."""
    text = (text or "").strip()
    if len(text) > MAX_GOAL:
        raise LabError(f"Описание длиннее {MAX_GOAL} знаков — перечислите нужные поля короче")
    view = _view(layer)
    cols = [view.column(c, st.SAMPLE) for c in range(view.width)]
    names = [view.names[c] or f"Колонка {c + 1}" for c in range(view.width)]
    alive = [c for c in range(view.width) if any(not vl.blank(v) for v in cols[c])]
    used: set[str] = set()
    fields: list[dict[str, Any]] = []
    unclear: list[str] = []
    missing: list[str] = []
    conds: list[tuple[str, str, str]] = []
    wants: list[dict[str, Any]] = []
    goal = text
    keys = [m[1].strip() for m in _KEY.finditer(goal)]
    goal = _KEY.sub(",", goal)
    for p in _phrases(goal):
        req = bool(_REQ.search(p))
        p = _REQ.sub("", p).strip()
        m = _COND.match(re.sub(r"^(?:только|где|если|с|со)\s+", "", p, flags=re.I))
        if m and (m["f"].strip() or m["op"].lower() in ("дороже", "дешевле")):
            who = re.sub(r"\b(?:только|где|если|котор\w+)\b", "", m["f"], flags=re.I).strip() or "цена"
            conds.append((who if m["op"].lower() not in ("дороже", "дешевле") else "цена", _OPS[" ".join(m["op"].lower().split())], m["n"].strip()))
            p = "" if m["op"].lower() in ("дороже", "дешевле") else who
        if not p:
            continue
        if not {st.stem(w) for w in st.words(p)} - {st.stem(w) for w in _NOISE}:
            continue
        wants.append({"title": p[:60], "hint": word_type(p), "required": req})
    for k in keys:
        if not any(st.name_sim(k, w["title"]) >= .5 for w in wants):
            wants.insert(0, {"title": k[:60], "hint": word_type(k), "required": True})
    if not wants and not text:
        wants = [{"title": names[c][:60], "hint": word_type(names[c]), "required": False, "col": c} for c in alive[:en.MAX_FIELDS]
                 if not (view.grid["kind"] == "text" and names[c] in (src.WHOLE,) and len(alive) > 2)]
    # Совместное назначение: два поля не могут занять одну колонку, спор решает общий счёт.
    if wants:
        W = []
        for w in wants:
            row = []
            for c in range(view.width):
                if c not in alive:
                    row.append(-3.0)
                    continue
                if w.get("col") == c:
                    row.append(9.0)
                    continue
                s = 1.6 * st.name_sim(w["title"], names[c])
                if w["hint"]:
                    s += .7 * (st.type_fit(w["hint"], cols[c]) - .5) * 2 if w["hint"] != "code" else .1
                row.append(s)
            W.append(row)
        n = len(wants)
        big = [r + [.75 if i == j else -50.0 for j in range(n)] for i, r in enumerate(W)]
        total, ans = st.solve(big)
        for i, w in enumerate(wants):
            c = ans[i]
            alt = [r[:] for r in big]
            alt[i][c] = -100.0
            t2, a2 = st.solve(alt)
            if c >= view.width:
                cand = max(alive, key=lambda x: W[i][x])
                missing.append(w["title"])
                fields.append({"id": _fid(w["title"], used), "title": _cap(w["title"]), "type": w["hint"] or "text", "required": w["required"],
                               "key": False, "hints": [], "why": f"в материале не нашлось; ближе всего «{names[cand]}»", "col": None})
                continue
            typ = _col_type(cols[c], w["hint"])
            f = {"id": _fid(w["title"], used), "title": _cap(w["title"]), "type": typ, "required": w["required"], "key": False,
                 "hints": [names[c]] if view.names[c] else [], "col": c, "name": names[c],
                 "why": _why(w, names[c], typ, cols[c], view)}
            if total - t2 < st.MARGIN and a2[i] < view.width:
                f["doubt"] = names[a2[i]]
            fields.append(f)
    if len(fields) > en.MAX_FIELDS:
        raise LabError(f"Полей больше {en.MAX_FIELDS} — разделите на две схемы")
    if not fields:
        raise LabError("Не понял, что извлекать. Перечислите поля через запятую, например: название, цена, срок")
    if not any(f["col"] is not None for f in fields):
        raise LabError("Ни одного из этих полей в материале не нашлось. Есть: " + ", ".join(names[c] for c in alive[:12]))
    _set_key(fields, keys, cols, view)
    checks = []
    for who, op, n in conds:
        f = max((f for f in fields if f["type"] in vl.NUMERIC), key=lambda f: st.name_sim(who, f["title"]), default=None)
        num = vl.readings("number", n)
        if f and st.name_sim(who, f["title"]) >= .4 and num:
            checks.append({"field": f["id"], "op": op, "value": next(iter(num.values()))[0]})
        else:
            unclear.append(f"условие «{who} {op} {n}»")
    schema = {"goal": text, "fields": fields, "links": [], "checks": checks}
    learn(schema, view, {f["id"]: f["col"] for f in fields if f["col"] is not None})
    for f in fields:
        f.pop("col")
    return {"schema": schema, "unclear": unclear, "missing": missing,
            "columns": [{"name": names[c], "type": vl.guess_type(cols[c])[0], "sample": [v[:60] for v in cols[c] if not vl.blank(v)][:3]} for c in alive]}


def _cap(s: str) -> str:
    return s[:1].upper() + s[1:]


def _why(w: dict[str, Any], name: str, typ: str, raws: list[str], view: st.View) -> str:
    full = [v for v in raws if not vl.blank(v)]
    n = sum(1 for v in full if vl.readings(typ, v))
    s = f"колонка «{name}»" if view.grid["kind"] == "table" else f"метка «{name}» в тексте"
    return f"{s}; {vl.TYPES[typ]}: читается {n} из {len(full)}" + (f", пусто {len(raws) - len(full)}" if len(raws) > len(full) else "")


def _set_key(fields: list[dict[str, Any]], keys: list[str], cols: list[list[str]], view: st.View) -> None:
    """Ключ — по чему одну и ту же запись узнают в разных источниках."""
    got = [f for f in fields if f["col"] is not None]
    if keys:
        for k in keys:
            f = max(got, key=lambda f: st.name_sim(k, f["title"]))
            f["key"] = True
        return
    best = None
    for f in got:
        if f["type"] not in ("text", "code", "email", "phone", "url", "number"):
            continue
        vals = [v for v in cols[f["col"]] if not vl.blank(v)]
        if not vals:
            continue
        uniq = len(set(vals)) / len(vals)
        c = {st.concept(w) for w in st.words(f.get("name", "") + " " + f["title"])}
        s = uniq + (.5 if "артикул" in c else .35 if "название" in c else 0) + (.2 if f["type"] in ("code", "email", "phone") else 0)
        s -= .8 if f["type"] == "number" and "артикул" not in c else 0
        s -= .3 if sum(map(len, vals)) / len(vals) > 80 else 0
        if uniq >= .8 and (best is None or s > best[0]):
            best = (s, f)
    if best:
        best[1]["key"] = True


def learn(schema: dict[str, Any], view: st.View, cols: dict[str, int]) -> None:
    """Запомнить образец: профиль колонок и связи между ними. По ним поле узнают после смены формата."""
    data = {}
    pct = set()
    for f in schema["fields"]:
        c = cols.get(f["id"])
        if c is None:
            continue
        raws = view.column(c)
        f["profile"] = st.profile(raws[:2000])
        if view.names[c] and view.names[c] not in f["hints"]:
            f["hints"] = [*f["hints"], view.names[c]][-8:]
        if f["type"] in vl.NUMERIC:
            data[f["id"]] = st.numbers(raws[:iv.SAMPLE], st.unit_of(view.head_cell(c))[1])
            if f["type"] == "percent" or "%" in view.names[c] or any(st.concept(w) == "скидка" for w in st.words(f["title"] + " " + view.names[c])):
                pct.add(f["id"])
    schema["links"] = iv.mine(data, pct)


def _clean_profile(p: Any) -> dict[str, Any]:
    """Профиль нужен сопоставлению, поэтому битый профиль — это поле без образца, а не падение при счёте."""
    if not isinstance(p, dict) or p.get("type") not in vl.TYPES:
        return {}
    try:
        out: dict[str, Any] = {"n": int(p["n"]), "type": p["type"], **{k: float(p[k]) for k in ("share", "fill", "uniq", "len", "digits")}}
        if p.get("num"):
            a, b, c = (float(x) for x in p["num"])
            out.update(num=[a, b, c], whole=float(p["whole"]))
        nums = [v for v in out.values() if isinstance(v, float)] + out.get("num", [])
        if not all(0 <= x < 1e40 for x in nums):
            return {}
        if isinstance(p.get("vocab"), list):
            out["vocab"] = [str(v)[:200] for v in p["vocab"][:30]]
        return out
    except (KeyError, TypeError, ValueError, OverflowError):
        return {}


def check_schema(s: Any) -> dict[str, Any]:
    """Схема с экрана — недоверенные данные: только известные поля и допустимые значения."""
    if not isinstance(s, dict) or not isinstance(s.get("fields"), list) or not 1 <= len(s["fields"]) <= en.MAX_FIELDS:
        raise LabError("В схеме должно быть от 1 до %d полей" % en.MAX_FIELDS)
    fields, ids = [], set()
    for f in s["fields"]:
        if not isinstance(f, dict):
            raise LabError("Поле схемы не разобрано")
        title = " ".join(str(f.get("title") or "").split())[:60]
        if not title:
            raise LabError("У каждого поля должно быть название")
        if f.get("type") not in vl.TYPES:
            raise LabError(f"У поля «{title}» неизвестный тип")
        fid = str(f.get("id") or "")
        if not re.fullmatch(r"[a-zа-я0-9_]{1,40}", fid) or fid in ids:
            fid = _fid(title, ids)
        ids.add(fid)
        fields.append({"id": fid, "title": title, "type": f["type"], "required": bool(f.get("required")), "key": bool(f.get("key")),
                       "hints": [str(h)[:80] for h in f.get("hints") or [] if str(h).strip()][:8], "why": str(f.get("why") or "")[:300],
                       "profile": _clean_profile(f.get("profile"))})
    numeric = {f["id"] for f in fields if f["type"] in vl.NUMERIC}
    links = [{"op": x["op"], "a": x["a"], "b": x["b"], "c": x["c"]} for x in s.get("links") or []
             if isinstance(x, dict) and x.get("op") in iv.OPS and {x.get("a"), x.get("b"), x.get("c")} <= numeric
             and len({x["a"], x["b"], x["c"]}) == 3][:20]
    checks = []
    for c in s.get("checks") or []:
        if isinstance(c, dict) and c.get("field") in numeric and c.get("op") in (">", "<", ">=", "<="):
            d = iv.dec(str(c.get("value")))
            if d is not None and d.is_finite() and abs(d) < Decimal(10) ** 18:
                checks.append({"field": c["field"], "op": c["op"], "value": vl._dec(d)})
    return {"goal": str(s.get("goal") or "")[:MAX_GOAL], "fields": fields, "links": links, "checks": checks[:20]}
