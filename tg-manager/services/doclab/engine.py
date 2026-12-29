"""Схема + слой → значения, вопросы и учёт всего, что в материале есть.

Правило одно: сомнение не превращается в значение. У ячейки либо одно
прочтение, либо статус с причиной и вариантами. Результат хранится сжато
(правило — у колонки, исключения — у ячейки), а доказательство любого
значения собирается из него и слоя: `proof_of`.
"""
from __future__ import annotations

import re
from decimal import Decimal
from typing import Any

from services.doclab import LabError
from services.doclab import invariants as iv
from services.doclab import source as src
from services.doclab import structure as st
from services.doclab import values as vl

STATUS = {"ok": "значение", "ambiguous": "неоднозначно", "unreadable": "не читается", "unknown": "источник говорит: неизвестно",
          "empty": "пусто", "absent": "поля нет в материале", "suspect": "противоречит связи"}
LEVEL = {"checked": "сходится с другими полями строки", "sure": "читается однозначно", "inferred": "вывод по соседним данным"}
MAX_FIELDS = 24

Schema = dict[str, Any]
Result = dict[str, Any]


def _choose(schema: Schema, layer: src.Layer, answers: dict[str, Any], use: tuple[str, ...] | None = None) -> list[tuple[st.View, dict[str, Any]]]:
    """Лучшая гипотеза о раскладке; листы той же структуры обрабатываются вместе."""
    fields = schema["fields"]
    kw = {"use": use} if use else {}
    best = []
    for gi, g in enumerate(layer["grids"][:30]):
        top = None
        for rank, (ls, view) in enumerate(st.layouts(g, gi)):
            if not view.data():
                continue
            m = st.match(view, fields, schema.get("links"), **kw)
            s = sum(x["score"] for x in m.values()) + 2 * ls
            if top is None or s > top[0] + 1e-9:
                top = (s, view, m)
        if top:
            best.append(top)
    if not best:
        raise LabError("В материале нет строк с данными")
    lead = max(best, key=lambda x: x[0])
    got = {f for f, x in lead[2].items() if x["col"] is not None}
    out = []
    for s, view, m in best:
        mine = {f for f, x in m.items() if x["col"] is not None}
        if view is lead[1] or (got and mine >= got and s >= .85 * lead[0]
                               and [n.lower() for n in view.names] == [n.lower() for n in lead[1].names]):
            out.append((view, m))
    pick = answers.get("columns") or {}
    for view, m in out:                       # ответ человека сильнее любых улик
        for fid, name in pick.items():
            if fid in m:
                c = next((i for i, n in enumerate(view.names) if n == name), None) if name else None
                if c is not None or name == "":
                    m[fid] = {"col": c, "why": ["вы указали колонку"], "margin": 9.0, "other": None, "score": 9.0}
    return out


def _style(raw: str) -> str:
    return "slash" if re.match(r"\s*\d{1,2}[/\-]", raw) else "dot"


def _reading(f: dict[str, Any], raws: list[str], answers: dict[str, Any]) -> dict[str, Any]:
    """Прочтение колонки. Даты через точку и через дробь в одной колонке — два
    разных источника: одно другому ничего не доказывает."""
    if f["type"] == "date":
        by: dict[str, list[str]] = {}
        for v in raws:
            if re.match(r"\s*\d{1,2}[./\-]\d", v):
                by.setdefault(_style(v), []).append(v)
        if len(by) > 1:
            got = {k: _reading(f, v, answers) for k, v in by.items()}
            return {"use": None, "by": {k: r["use"] for k, r in got.items()}, "alive": [], "level": "inferred",
                    "why": "в колонке два способа записи дат, каждый прочитан отдельно", "split": [s for r in got.values() for s in r["split"]],
                    "against": {}}
    sv = vl.survivors(f["type"], raws)
    alive, split = sv["alive"], sv["split"]
    told = (answers.get("readings") or {}).get(f["id"])
    if told in alive or (told and not alive and told in vl.READERS[f["type"]]):
        return {"use": told, "why": "вы выбрали: " + vl.READING_RU[told], "level": "sure", "split": [], "against": sv["against"]}
    if len(alive) == 1:
        a = sv["against"]
        why = ""
        if a:
            other, cell = next(iter(a.items()))
            why = f"{vl.READING_RU[alive[0]]}: иначе не прочитать «{cell[:40]}»"
        return {"use": alive[0], "why": why, "level": "sure", "split": [], "against": a}
    if split and f["type"] == "date" and "dmy" in alive and not any(re.search(r"[/\-]", s) for s in split):
        return {"use": "dmy", "why": "числа через точку: так пишут «день.месяц.год»", "level": "inferred", "split": [], "against": sv["against"]}
    if not split:
        return {"use": alive[0] if alive else None, "why": "", "level": "sure", "split": [], "against": sv["against"]}
    return {"use": None, "alive": alive, "why": "в колонке смешаны форматы" if not alive else "", "level": "sure", "split": split,
            "against": sv["against"]}


def _settle_by_links(schema: Schema, cols: dict[str, dict[str, Any]], raws: dict[str, list[str]]) -> None:
    """Двойное прочтение числа решает связь: берём то, при котором строки сходятся."""
    for inv in schema.get("links") or []:
        fs = [inv[k] for k in "abc"]
        if any(f not in raws for f in fs):
            continue
        open_ = [f for f in dict.fromkeys(fs) if cols[f]["reading"].get("split")]
        if not open_:
            continue
        good = []
        for name in ("comma", "point"):
            data = {}
            for f in fs:
                t = cols[f]["type"]
                rd = name if f in open_ else cols[f]["reading"]["use"]
                data[f] = _nums(t, rd, cols[f].get("unit"), raws[f][:st.SAMPLE])
            ok, n = iv._share(inv["op"], data[inv["a"]], data[inv["b"]], data[inv["c"]])
            good.append((ok / n if n else 0.0, n, name))
        good.sort(reverse=True)
        if good[0][1] >= 3 and good[0][0] >= iv.MIN_SHARE and good[1][0] < .5:
            title = {f["id"]: f["title"] for f in schema["fields"]}
            for f in open_:
                cols[f]["reading"] = {"use": good[0][2], "split": [], "against": {}, "level": "inferred",
                                      "why": f"{vl.READING_RU[good[0][2]]}: только так сходится {iv.text(inv, title)}"}


def _cell(f: dict[str, Any], rd: dict[str, Any], raw: str) -> tuple[str, str, dict[str, Any]]:
    """(значение, единица, исключение) одной ячейки."""
    b = vl.blank(raw)
    if b:
        return "", "", {"s": b}
    r = vl.readings(f["type"], raw)
    if not r:
        return "", "", {"s": "unreadable"}
    use = rd["use"] or (rd.get("by") or {}).get(_style(raw))
    if use:
        if use in r:
            return (*r[use], {} if rd["use"] else {"rd": use})
        return "", "", {"s": "unreadable"}
    uniq = {v: n for n, v in r.items() if not rd.get("alive") or n in rd["alive"]}
    if len(uniq) == 1:
        (v, u), n = next(iter(uniq.items()))
        return v, u, {"rd": n}
    return "", "", {"s": "ambiguous", "alts": [{"v": v, "u": u, "rd": n} for (v, u), n in uniq.items()]}


def _with_unit(head: list[Any] | None, v: str, u: str, ex: dict[str, Any]) -> tuple[str, str, dict[str, Any]]:
    """Единица из шапки действует на ячейки, у которых нет своей."""
    if not head or u:
        return v, u, ex
    cur, power = head
    if ex.get("alts"):
        ex = {**ex, "alts": [{**a, "v": vl._dec(Decimal(a["v"]).scaleb(power)), "u": a["u"] or cur} for a in ex["alts"]]}
    return (vl._dec(Decimal(v).scaleb(power)), cur, ex) if v else (v, u, ex)


def run(schema: Schema, layer: src.Layer, answers: dict[str, Any] | None = None, *, use: tuple[str, ...] | None = None) -> Result:
    """Извлечь записи. Одинаковые схема, слой и ответы дают одинаковый результат."""
    answers = answers or {}
    fields = schema["fields"]
    title = {f["id"]: f["title"] for f in fields}
    parts = _choose(schema, layer, answers, use)
    out: Result = {"parts": [], "rows": [], "questions": [], "losses": []}
    for view, m in parts:
        data = view.data()
        cols: dict[str, dict[str, Any]] = {}
        raws: dict[str, list[str]] = {}
        for f in fields:
            x = m[f["id"]]
            c = x["col"]
            cols[f["id"]] = {"col": c, "name": view.names[c] if c is not None else "", "type": f["type"], "why": x["why"],
                             "margin": x["margin"], "other": x["other"],
                             "other_name": _col_name(view, x["other"]) if x["other"] is not None else ""}
            if c is not None:
                raws[f["id"]] = [view.rows[i][c] for i in data]
                cols[f["id"]]["reading"] = _reading(f, raws[f["id"]], answers)
                if f["type"] in ("money", "number"):
                    cur, power = st.unit_of(view.head_cell(c))
                    if power or (cur and f["type"] == "money"):
                        cols[f["id"]]["unit"] = [cur if f["type"] == "money" else "", power]
                        cols[f["id"]]["why"] = [*x["why"], "единица из шапки"]
        _settle_by_links(schema, cols, raws)
        links = _live_links(schema, cols, raws, answers.get("links_off") or [], title)
        part = {"grid": view.index, "flip": view.flip, "head": view.head, "names": [n[:80] for n in view.names], "cols": cols,
                "count": {k: view.kinds.count(k) for k in dict.fromkeys(view.kinds)}}
        part["links_off"] = [iv.text(i, title) for i in schema.get("links") or [] if i not in links
                             and all(cols.get(i[k], {}).get("col") is not None for k in "abc")]
        for pos, i in enumerate(data):
            out["rows"].append({"g": len(out["parts"]), "r": i, **_record(fields, cols, raws, pos, links, view, i)})
        out["parts"].append(part)
        _questions(out, fields, cols, raws, view)
        out["losses"] += losses(view, layer)
    out["digest"] = src.digest([[r["v"], r["x"]] for r in out["rows"]])
    return out


def _col_name(view: st.View, c: int) -> str:
    return view.names[c] or f"колонка {c + 1}"


def _doubt(col: dict[str, Any]) -> bool:
    return col["col"] is not None and st.doubtful(col)


def _live_links(schema: Schema, cols: dict[str, Any], raws: dict[str, list[str]], told: list[str], title: dict[str, str]) -> list[dict[str, Any]]:
    """Связь судит строки, только если в этом материале она вообще действует."""
    live = []
    for inv in schema.get("links") or []:
        fs = [inv[k] for k in "abc"]
        if any(f not in raws or not cols[f]["reading"]["use"] for f in fs):
            continue
        data = {f: _nums(cols[f]["type"], cols[f]["reading"]["use"], cols[f].get("unit"), raws[f][:1000]) for f in fs}
        ok, n = iv._share(inv["op"], data[inv["a"]], data[inv["b"]], data[inv["c"]])
        if n >= 3 and ok / n >= .6:
            live.append(inv)
        elif n >= 3 and iv.text(inv, title) not in told:
            # В образце сходилось, здесь — нет: сменилась единица, колонка или смысл.
            for f in fs:
                cols[f]["off"] = iv.text(inv, title)
    for inv in live:                          # поле, подтверждённое другой связью, вне подозрений
        for k in "abc":
            cols[inv[k]].pop("off", None)
    return live


def _nums(typ: str, rd: str, unit: list[Any] | None, raws: list[str]) -> list[Decimal | None]:
    power = unit[1] if unit else 0
    out = []
    for v in raws:
        r = vl.readings(typ, v)
        d = iv.dec(r[rd][0]) if rd in r else None
        out.append(d.scaleb(power) if d is not None and power else d)
    return out


def _record(fields: list[dict[str, Any]], cols: dict[str, Any], raws: dict[str, list[str]], pos: int, links: list[dict[str, Any]],
            view: st.View, i: int) -> dict[str, Any]:
    v: dict[str, str] = {}
    x: dict[str, dict[str, Any]] = {}
    num: dict[str, Decimal | None] = {}
    for f in fields:
        fid = f["id"]
        c = cols[fid]
        if c["col"] is None:
            x[fid] = {"s": "absent"}
            continue
        val, unit, ex = _with_unit(c.get("unit"), *_cell(f, c["reading"], raws[fid][pos]))
        if unit:
            ex = {**ex, "u": unit}
        if val and c.get("off"):
            ex, val = {**ex, "s": "ambiguous", "alts": [{"v": val, "u": unit}], "off": 1}, ""
        if val and _doubt(c):
            # Почти так же хорошо подходит другая колонка — это два кандидата, а не значение.
            alts = [{"v": val, "u": unit, "col": c["name"] or _col_name(view, c["col"])}]
            if c["other"] is not None:
                a, u2, _ = _cell(f, _reading(f, [view.rows[i][c["other"]]], {}), view.rows[i][c["other"]])
                alts.append({"v": a, "u": u2, "col": c["other_name"]})
            ex, val = {"s": "ambiguous", "alts": alts, "map": 1}, ""
        if val:
            v[fid] = val
            if f["type"] in vl.NUMERIC:
                num[fid] = iv.dec(val)
        if ex:
            x[fid] = ex
    row: dict[str, Any] = {"v": v, "x": x}
    if links:
        bad = iv.diagnose(links, num)
        if bad:
            for fid in bad["cells"]:
                x[fid] = {**x.get(fid, {}), "s": "suspect", "was": v.pop(fid, "")}
            row["bad"] = {"cells": bad["cells"], "links": [[b["op"], b["a"], b["b"], b["c"]] for b in bad["broken"]], "fix": bad["fix"]}
        ok = sorted({inv[k] for inv in links for k in "abc" if all(inv[q] in v for q in "abc")})
        if ok:
            row["ok"] = ok
    return row


def _questions(out: Result, fields: list[dict[str, Any]], cols: dict[str, Any], raws: dict[str, list[str]], view: st.View) -> None:
    """Один вопрос на причину, а не на ячейку. Ответ решает всю колонку."""
    seen = {(q["field"], q["kind"]) for q in out["questions"]}
    for f in fields:
        c = cols[f["id"]]
        if c["col"] is None:
            near = c["other_name"]
            if f.get("required") and (f["id"], "absent") not in seen:
                out["questions"].append({"field": f["id"], "kind": "absent", "cells": len(view.data()),
                                         "text": f"В материале не нашлось поле «{f['title']}»."
                                                 + (f" Ближе всего «{near}», но улик мало." if near else ""),
                                         "options": [{"v": n, "label": _short(n)} for n in dict.fromkeys(view.names) if n][:20]})
            continue
        if _doubt(c) and (f["id"], "column") not in seen:
            here = _col_name(view, c["col"])
            opts = [{"v": n, "label": _short(n)} for n in dict.fromkeys([view.names[c["col"]], c["other_name"] if c["other"] is not None else ""]) if n]
            out["questions"].append({"field": f["id"], "kind": "column", "cells": len(raws[f["id"]]),
                                     "text": f"«{f['title']}» — это «{here}»?" + (f" Почти так же подходит «{c['other_name']}»." if c["other_name"]
                                                                                  else " Уверенных признаков нет."),
                                     "options": opts + [{"v": "", "label": "Такого поля нет"}]})
        if c.get("off") and not any(q["kind"] == "link" and q["v"] == c["off"] for q in out["questions"]):
            out["questions"].append({"field": f["id"], "kind": "link", "v": c["off"], "cells": len(raws[f["id"]]),
                                     "text": f"В образце сходилось {c['off']}, а здесь — нет. Возможно, сменилась единица («тыс.») или колонка.",
                                     "options": [{"v": c["off"], "label": "Значения верны, связь больше не действует"}]})
        rd = c.get("reading") or {}
        if rd.get("split") and (f["id"], "reading") not in seen:
            cell = max(rd["split"], key=lambda s: raws[f["id"]].count(s))
            r = vl.readings(f["type"], cell)
            names = [n for n in (rd.get("alive") or r) if n in r]
            mixed = not rd.get("alive")
            out["questions"].append({"field": f["id"], "kind": "reading", "cells": sum(1 for v in raws[f["id"]] if v in set(rd["split"])),
                                     "text": f"Как читать «{cell}» в поле «{f['title']}»?"
                                             + (" В колонке смешаны два формата, поэтому ответ применится только к двусмысленным ячейкам." if mixed else ""),
                                     "options": [{"v": n, "label": f"{human(f['type'], *r[n])} — {vl.READING_RU[n]}"} for n in names]})


def _short(s: str) -> str:
    return s if len(s) <= 40 else s[:39] + "…"


def human(typ: str, v: str, u: str = "") -> str:
    """Значение для показа: 2026-04-03 → 03.04.2026, 5990 RUB → 5 990 ₽."""
    if not v:
        return ""
    if typ == "date":
        y, m, d = v.split("-")
        return f"{d}.{m}.{y}"
    if typ in vl.NUMERIC:
        w, _, fr = v.partition(".")
        neg, w = w.startswith("-"), w.lstrip("-")
        w = re.sub(r"(?<=\d)(?=(\d{3})+$)", "\u00a0", w)
        sign = {"RUB": "₽", "USD": "$", "EUR": "€", "KZT": "₸", "%": "%"}.get(u, u)
        return ("−" if neg else "") + w + ("," + fr if fr else "") + ("\u00a0" + sign if sign else "")
    return v


# ── Потери: что материал сам говорит о своей полноте ────────────────────────

def losses(view: st.View, layer: src.Layer) -> list[dict[str, Any]]:
    """Контрольные суммы, объявленное число позиций и разрывы нумерации."""
    out: list[dict[str, Any]] = []
    data = view.data()
    if not data or layer["grids"][view.index]["kind"] == "text":
        return out
    totals = [i for i, k in enumerate(view.kinds) if k == "total"]
    grand = totals[-1] if totals else None
    if grand is not None and grand > data[-1] or grand is not None and len(totals) == 1:
        for c in range(view.width):
            cell = view.rows[grand][c]
            if vl.blank(cell) or not vl.readings("money", cell):
                continue
            nums = st.numbers([view.rows[i][c] for i in data] + [cell])
            want, have = nums[-1], [n for n in nums[:-1] if n is not None]
            if want is None or len(have) < 2:
                continue
            got = sum(have, Decimal(0))
            whole = len(have) == len(data)
            if iv.close(got, want):
                out.append({"kind": "total", "ok": True, "at": view.at(grand, c),
                            "text": f"Итог колонки «{_col_name(view, c)}» сходится: {human('number', vl._dec(want))}"})
            elif got < want * Decimal("5") and got > want / Decimal("1000") and _totalish(view, c):
                out.append({"kind": "total", "ok": False, "at": view.at(grand, c),
                            "text": f"Итог колонки «{_col_name(view, c)}» в материале {human('number', vl._dec(want))}, а по строкам выходит "
                                    f"{human('number', vl._dec(got))}" + ("" if whole else " (часть ячеек не прочитана)")})
    for i, k in enumerate(view.kinds):
        if k not in ("total", "title", "section"):
            continue
        for c, cell in enumerate(view.rows[i]):
            m = COUNT.search(cell)
            if m:
                want_n = int(re.sub(r"\s", "", m[1] or m[2]))
                out.append({"kind": "count", "ok": want_n == len(data), "at": view.at(i, c),
                            "text": f"В материале заявлено {want_n} строк, прочитано {len(data)}"})
    for c in range(view.width):
        nums = [view.rows[i][c].strip() for i in data]
        whole_nums = [int(n) for n in nums if n.isdigit() and len(n) < 7]
        if len(whole_nums) < max(5, .9 * len(data)) or not (concept_no(view.names[c]) or c == 0):
            continue
        steps = [b - a for a, b in zip(whole_nums, whole_nums[1:])]
        if steps and sum(s == 1 for s in steps) >= .8 * len(steps) and all(s > 0 for s in steps):
            gaps = [(a + 1, b - 1) for a, b in zip(whole_nums, whole_nums[1:]) if b - a > 1]
            if whole_nums[0] != 1 and whole_nums[0] < 100_000:
                gaps.insert(0, (1, whole_nums[0] - 1))
            lost = sum(b - a + 1 for a, b in gaps)
            out.append({"kind": "numbers", "ok": not gaps, "at": view.at(data[0], c),
                        "text": f"Нумерация без пропусков: {whole_nums[0]}–{whole_nums[-1]}" if not gaps else
                        "В нумерации нет строк " + ", ".join(f"{a}–{b}" if a != b else str(a) for a, b in gaps[:5]) + f" (всего {lost})"})
            break
    return out


COUNT = st.COUNT_RE


def concept_no(name: str) -> bool:
    return any(w in ("№", "n", "no", "номер", "#", "пп", "п") for w in st.words(name))


def _totalish(view: st.View, c: int) -> bool:
    """Цены за штуку не складывают: расхождение по ним — не потеря."""
    ws = {st.concept(w) for w in st.words(view.names[c])}
    return "цена" not in ws or "сумма" in ws


# ── Доказательство ──────────────────────────────────────────────────────────

def address(result: Result, row: dict[str, Any], fid: str) -> list[int] | None:
    p = result["parts"][row["g"]]
    c = p["cols"][fid]["col"]
    if c is None:
        return None
    return [p["grid"], c, row["r"]] if p["flip"] else [p["grid"], row["r"], c]


def level(result: Result, row: dict[str, Any], fid: str) -> str:
    if fid in row.get("ok", ()):
        return "checked"
    rd = result["parts"][row["g"]]["cols"][fid].get("reading") or {}
    return rd.get("level", "sure")


def proof_of(schema: Schema, layer: src.Layer, result: Result, row: dict[str, Any], fid: str,
             digest: str | None = None) -> dict[str, Any]:
    """Всё, что нужно для проверки значения без этого модуля."""
    at = address(result, row, fid)
    f = next(x for x in schema["fields"] if x["id"] == fid)
    ex = row["x"].get(fid, {})
    col = result["parts"][row["g"]]["cols"][fid]
    p = {"field": fid, "type": f["type"], "status": ex.get("s", "ok"), "v": row["v"].get(fid, ""), "u": ex.get("u", ""), "at": at,
         "layer": digest or src.digest(layer), "raw": "", "reading": ex.get("rd") or (col.get("reading") or {}).get("use") or "",
         "why": [*col["why"], *([col["reading"]["why"]] if (col.get("reading") or {}).get("why") else [])],
         "row": src.row_digest([str(at[1]), *layer["grids"][at[0]]["rows"][at[1]]]) if at else "",
         "level": level(result, row, fid) if ex.get("s", "ok") == "ok" else ""}
    if at:
        g = layer["grids"][at[0]]
        p["raw"] = g["rows"][at[1]][at[2]]
        if g["kind"] == "text":
            p["span"] = g["spans"][at[1]][at[2]]
        if col.get("unit"):
            part = result["parts"][row["g"]]
            h = part["head"]
            p["head"] = None if g["kind"] == "text" else [at[0], at[1], h] if part["flip"] else [at[0], h, at[2]]
            p["head_raw"] = g["head"][at[2]] if g["kind"] == "text" else g["rows"][p["head"][1]][p["head"][2]]
    return p
