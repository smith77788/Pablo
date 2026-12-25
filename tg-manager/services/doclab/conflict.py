"""Сравнение источников: чем именно отличаются значения и почему их нельзя сложить.

Обычный выбор большинством отвечает «чему верить» и молчит, что именно не
сошлось. Здесь ответ — вид расхождения с объяснением. Значение объявляется
общим, только если источники говорят одно и то же; во всех остальных случаях
варианты остаются рядом, у каждого — своё доказательство.
"""
from __future__ import annotations

import re
from decimal import Decimal
from typing import Any

from services.doclab import engine as en
from services.doclab import invariants as iv

KIND = {"same": "совпадает", "single": "только в одном источнике", "gap": "есть не везде", "unknown": "один источник говорит «неизвестно»",
        "version": "изменилось между версиями", "reading": "разные прочтения одной записи", "misread": "похоже на ошибку распознавания",
        "unit": "разные единицы", "inside": "источник противоречит сам себе", "conflict": "настоящее противоречие",
        "nothing": "значения нет нигде"}
OPEN = ("reading", "misread", "unit", "inside", "conflict")


def key_text(v: str) -> str:
    s = re.sub(r"[«»\"'“”„`]", "", v.lower().replace("ё", "е"))
    return " ".join(re.sub(r"\s*([\-–—/,.])\s*", r"\1", s).split())


def entity_key(schema: dict[str, Any], row: dict[str, Any]) -> str:
    """Ключ записи. Пустой — запись нельзя ни с чем сопоставить, и она не сливается."""
    ks = [f["id"] for f in schema["fields"] if f.get("key")]
    parts = [key_text(row["v"].get(k, "")) for k in ks]
    return "\x1f".join(parts) if ks and all(parts) else ""


def cell(schema_type: str, row: dict[str, Any], fid: str) -> dict[str, Any]:
    x = row["x"].get(fid, {})
    out = {"s": x.get("s", "ok"), "v": row["v"].get(fid, ""), "u": x.get("u", ""), "t": schema_type}
    if x.get("alts"):
        out["alts"] = [{"v": a["v"], "u": a["u"]} for a in x["alts"]]
    if out["s"] == "suspect":
        out["was"] = x.get("was", "")
        fix = (row.get("bad") or {}).get("fix")
        if fix and fix["field"] == fid:
            out["fix"] = fix["value"]
    return out


def _say(c: dict[str, Any]) -> str:
    return en.human(c["t"], c["v"], c["u"]) if c["v"] else en.STATUS[c["s"]]


def judge(cells: list[dict[str, Any]]) -> dict[str, Any]:
    """Одно поле одной записи во всех источниках → {kind, v?, u?, why}.

    cells: [{src, line, ver, s, v, u, t, alts?, was?, fix?}], line — какой это
    материал, ver — номер его версии (версии одного материала не спорят, а сменяются)."""
    latest: dict[Any, int] = {}
    for c in cells:
        latest[c["line"]] = max(latest.get(c["line"], 0), c["ver"])
    now = [c for c in cells if c["ver"] == latest[c["line"]]]
    old = [c for c in cells if c["ver"] != latest[c["line"]]]
    ok = [c for c in now if c["s"] == "ok" and c["v"]]
    # Единицу указали не все: недосказанность — не другая единица. Приговор об этом скажет.
    named = {c["u"] for c in ok if c["u"]}
    bare = len(named) == 1 and any(not c["u"] for c in ok)
    if bare:
        ok = [{**c, "u": c["u"] or next(iter(named))} for c in ok]
    vals = {(c["v"], c["u"]) for c in ok}
    by_line: dict[Any, set[tuple[str, str]]] = {}
    for c in ok:
        by_line.setdefault(c["line"], set()).add((c["v"], c["u"]))
    twice = [ln for ln, vs in by_line.items() if len(vs) > 1]
    amb = [c for c in now if c["s"] == "ambiguous"]
    sus = [c for c in now if c["s"] == "suspect"]
    if twice:
        a, b = sorted(by_line[twice[0]])[:2]
        t = ok[0]["t"]
        return {"kind": "inside", "why": f"в одном материале у этой записи и {en.human(t, *a)}, и {en.human(t, *b)}: дубль или другая позиция"}
    if len(vals) == 1:
        v, u = next(iter(vals))
        hit = {"v": v, "u": u}
        if amb:
            if all(any((a["v"], a["u"] or u) == (v, u) for a in c.get("alts", ())) for c in amb):
                return {"kind": "reading", **hit, "why": "двусмысленная запись читается и так, и этак; одно из прочтений совпадает "
                                                         f"с другим источником — {en.human(ok[0]['t'], v, u)}"}
            return {"kind": "conflict", "why": f"ни одно прочтение двусмысленной записи не даёт {en.human(ok[0]['t'], v, u)}"}
        if sus:
            if all(c.get("fix") == v or iv.misread(c.get("was", ""), v) for c in sus):
                return {"kind": "misread", **hit, "why": f"в другом источнике стоит {en.human(ok[0]['t'], sus[0]['was'], u)}, но там не сходится "
                                                         "расчёт строки, а отличие похоже на ошибку чтения"}
            return {"kind": "conflict", "why": "значение, которое не сходится с расчётом своей строки, не совпадает и с другим источником"}
        prev = {(c["v"], c["u"]) for c in old if c["v"]} - vals
        if prev:
            pv = max((c for c in old if (c["v"], c["u"]) in prev), key=lambda c: c["ver"])
            return {"kind": "version", **hit, "why": f"было {_say(pv)}, стало {en.human(ok[0]['t'], v, u)}"}
        if any(c["s"] == "unknown" for c in now):
            return {"kind": "unknown", **hit, "why": "один источник знает значение, другой прямо пишет, что оно неизвестно"}
        if len(ok) < len(now):
            return {"kind": "gap", **hit, "why": "в части источников значения нет: это пропуск, а не несогласие"}
        return {"kind": "same" if len(by_line) > 1 else "single", **hit, "why": "единица указана не во всех источниках" if bare else ""}
    if not vals:
        if amb or sus:
            return {"kind": "reading" if amb else "misread", "why": "нет ни одного однозначного значения"}
        return {"kind": "nothing", "why": "источник говорит, что значение неизвестно" if any(c["s"] == "unknown" for c in now) else ""}
    t = ok[0]["t"]
    units = {u for _, u in vals}
    if len(units) > 1:
        return {"kind": "unit", "why": "значения в разных единицах: " + ", ".join(sorted(en.human(t, *x) for x in vals))}
    if len(vals) == 2:
        a, b = sorted(v for v, _ in vals)
        if t in en.vl.NUMERIC and a and b and Decimal(a) != 0:
            q = Decimal(b) / Decimal(a)
            if q in (Decimal(1000), 1 / Decimal(1000)):
                return {"kind": "unit", "why": "отличаются ровно в тысячу раз: похоже, в одном источнике «тыс.» указано в шапке"}
        how = iv.misread(a, b) if t in en.vl.NUMERIC else ""
        if how.startswith(("похожие", "соседние", "сдвинут")):
            sure = {c["v"] for c in ok if c.get("lv") == "checked"}
            if len(sure) == 1:
                v = next(iter(sure))
                return {"kind": "misread", "v": v, "u": next(iter(units)),
                        "why": f"{how}; {en.human(t, v, next(iter(units)))} подтверждено расчётом своей строки"}
            return {"kind": "misread", "why": f"{how}; какое верно, по данным не установить"}
    return {"kind": "conflict", "why": "источники говорят разное: " + " и ".join(sorted(en.human(t, *x) for x in vals)[:4])}


def families(tables: dict[Any, dict[tuple[str, str], str]]) -> dict[Any, Any]:
    """Источники, которые переписаны друг с друга. {источник: {(запись, поле): значение}} → источник → глава семьи.

    Общая правда ничего не выдаёт: её знают все. Копию выдают общие ОШИБКИ —
    одинаковые значения там, где остальные источники согласны на другом."""
    names = list(tables)
    head = {n: n for n in names}
    for i, a in enumerate(names):
        for b in names[:i]:
            both = [k for k in tables[a] if k in tables[b]]
            odd = 0
            for k in both:
                v = tables[a][k]
                if tables[b][k] != v:
                    continue
                rest = [tables[c][k] for c in names if c not in (a, b) and k in tables[c]]
                odd += any(rest.count(x) >= 2 for x in set(rest) if x != v)
            if odd >= 2 and odd >= .05 * len(both):
                head[a] = head[b]
                break
    return head


def entity(schema: dict[str, Any], rows: list[dict[str, Any]]) -> dict[str, Any]:
    """rows: [{src, line, ver, i, row, lv:{fid: level}}] одной записи → поля с приговором."""
    out = {}
    for f in schema["fields"]:
        cells = [{**cell(f["type"], r["row"], f["id"]), "src": r["src"], "line": r["line"], "ver": r["ver"], "i": r["i"],
                  "lv": r["lv"].get(f["id"], "")} for r in rows]
        out[f["id"]] = {**judge(cells), "cells": [{k: c[k] for k in ("src", "i", "s", "v", "u") if c[k] != ""} for c in cells]}
    return out
