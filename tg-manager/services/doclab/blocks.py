"""Рабочее место: обработка из типизированных блоков.

У блока есть тип входа и выхода, поэтому неверная цепочка не собирается, и
причина видна до запуска. Блок детерминирован: одинаковый вход и настройки
дают одинаковый отпечаток, и повтор сверяется по нему.
"""
from __future__ import annotations

import csv
import io
import json
import re
from decimal import Decimal
from typing import Any

from services.doclab import LabError
from services.doclab import engine as en
from services.doclab import invariants as iv
from services.doclab import source as src
from services.doclab import values as vl

# вид → (название, вход, выход, сколько раз можно)
BLOCKS = {
    "source": ("Источник", None, "layer", 1), "extract": ("Извлечение", "layer", "records", 1),
    "normalize": ("Нормализация", "records", "records", 6), "check": ("Проверка", "records", "records", 6),
    "compare": ("Сравнение", "records", "entities", 1), "export": ("Экспорт", ("records", "entities"), "file", 1),
}
FLOW_RU = {"layer": "материал", "records": "записи", "entities": "сведённые записи", "file": "файл", None: "ничего"}
NORMS = {"lower": "строчными буквами", "upper": "заглавными буквами", "nopunct": "без кавычек и лишних знаков",
         "digits": "только цифры", "map": "замена по словарю"}
RULES = {"required": "заполнено", "unique": "не повторяется", ">": "больше", "<": "меньше", ">=": "не меньше", "<=": "не больше",
         "oneof": "одно из списка"}
FORMATS = {"csv": "CSV", "json": "JSON с доказательствами", "xlsx": "Excel"}
DEFAULT = [{"type": "source"}, {"type": "extract"}, {"type": "check", "rules": []}, {"type": "compare"}, {"type": "export", "format": "xlsx"}]


def check_chain(blocks: Any, schema: en.Schema) -> list[dict[str, Any]]:
    """Проверить типы и настройки. Ошибка называет блок и причину."""
    if not isinstance(blocks, list) or not 2 <= len(blocks) <= 16:
        raise LabError("В цепочке должно быть от 2 до 16 блоков")
    ids = {f["id"]: f for f in schema["fields"]}
    flow, count, out = None, {}, []
    for i, b in enumerate(blocks, 1):
        kind = b.get("type") if isinstance(b, dict) else None
        if kind not in BLOCKS:
            raise LabError(f"Блок {i}: неизвестный вид")
        name, need, gives, limit = BLOCKS[kind]
        count[kind] = count.get(kind, 0) + 1
        if count[kind] > limit:
            raise LabError(f"Блок {i} «{name}»: такой блок уже есть")
        if flow not in (need if isinstance(need, tuple) else (need,)):
            want = " или ".join(FLOW_RU[n] for n in (need if isinstance(need, tuple) else (need,)))
            raise LabError(f"Блок {i} «{name}» принимает {want}, а перед ним получается: {FLOW_RU[flow]}")
        flow = gives
        nb: dict[str, Any] = {"type": kind}
        if kind == "normalize":
            f, how = b.get("field"), b.get("how")
            if f not in ids:
                raise LabError(f"Блок {i} «{name}»: выберите поле")
            if ids[f]["type"] not in ("text", "code"):
                raise LabError(f"Блок {i} «{name}»: «{ids[f]['title']}» — {vl.TYPES[ids[f]['type']]}, он уже приведён к одному виду")
            if how not in NORMS:
                raise LabError(f"Блок {i} «{name}»: выберите, что сделать")
            nb.update(field=f, how=how)
            if how == "map":
                m = b.get("map") if isinstance(b.get("map"), dict) else {}
                m = {str(k).strip()[:200]: str(v).strip()[:200] for k, v in list(m.items())[:200] if str(k).strip()}
                if not m:
                    raise LabError(f"Блок {i} «{name}»: словарь замен пуст")
                nb["map"] = m
        elif kind == "check":
            rules = []
            for r in (b.get("rules") or [])[:20]:
                if not isinstance(r, dict) or r.get("field") not in ids or r.get("rule") not in RULES:
                    raise LabError(f"Блок {i} «{name}»: правило не разобрано")
                nr: dict[str, Any] = {"field": r["field"], "rule": r["rule"]}
                if r["rule"] in ("<", ">", "<=", ">="):
                    d = next(iter(vl.readings("number", str(r.get("value", ""))).values()), None)
                    if d is None or ids[r["field"]]["type"] not in vl.NUMERIC:
                        raise LabError(f"Блок {i} «{name}»: для «{ids[r['field']]['title']}» нужно числовое поле и число")
                    nr["value"] = d[0]
                elif r["rule"] == "oneof":
                    vals = r.get("value") if isinstance(r.get("value"), list) else str(r.get("value", "")).split(",")
                    nr["value"] = [str(v).strip()[:100] for v in vals if str(v).strip()][:50]
                    if not nr["value"]:
                        raise LabError(f"Блок {i} «{name}»: список допустимых значений пуст")
                rules.append(nr)
            nb["rules"] = rules
        elif kind == "compare":
            if not any(f.get("key") for f in schema["fields"]):
                raise LabError(f"Блок {i} «{name}»: не выбран ключ — поле, по которому узнают одну и ту же запись")
        elif kind == "export":
            nb["format"] = b.get("format") if b.get("format") in FORMATS else "xlsx"
            nb["personal"] = bool(b.get("personal"))
        out.append(nb)
    if out[0]["type"] != "source" or not any(b["type"] == "extract" for b in out):
        raise LabError("Цепочка начинается с источника и обязана содержать извлечение")
    return out


def norm_value(how: str, v: str, m: dict[str, str] | None = None) -> str:
    if how == "lower":
        return v.lower()
    if how == "upper":
        return v.upper()
    if how == "nopunct":
        return " ".join(re.sub(r"[^\w\s\-./+%]", " ", v).split())
    if how == "digits":
        return re.sub(r"\D", "", v)
    low = {k.lower(): x for k, x in (m or {}).items()}
    return low.get(v.lower(), v)


def normalize(b: dict[str, Any], rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Нормализованное значение помнит исходное: оно и остаётся в доказательстве."""
    out = []
    f = b["field"]
    for r in rows:
        v = r["v"].get(f)
        new = norm_value(b["how"], v, b.get("map")) if v else v
        if v and new != v:
            r = {**r, "v": {**r["v"], f: new}, "n": {**r.get("n", {}), f: [*r.get("n", {}).get(f, []), {"how": b["how"], "from": v, "to": new}]}}
            if not new:
                r["v"].pop(f)
                r["x"] = {**r["x"], f: {"s": "unreadable"}}
        out.append(r)
    return out


def violations(b: dict[str, Any], schema: en.Schema, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    title = {f["id"]: f for f in schema["fields"]}
    out = []
    for r in b["rules"]:
        f, rule = r["field"], r["rule"]
        bad = []
        if rule == "unique":
            seen: dict[str, int] = {}
            for i, row in enumerate(rows):
                v = row["v"].get(f)
                if v is None:
                    continue
                if v in seen:
                    bad.append(i)
                seen.setdefault(v, i)
        else:
            for i, row in enumerate(rows):
                v = row["v"].get(f)
                if rule == "required":
                    if v is None:
                        bad.append(i)
                elif v is not None and not _passes(rule, v, r["value"]):
                    bad.append(i)
        val = r.get("value")
        shown = ", ".join(val) if isinstance(val, list) else en.human("number", val) if val else ""
        out.append({"field": f, "rule": rule, "text": f"«{title[f]['title']}» {RULES[rule]}{' ' + shown if shown else ''}", "bad": len(bad), "rows": bad[:50]})
    return out


def _passes(rule: str, v: str, want: Any) -> bool:
    if rule == "oneof":
        return v.lower() in {x.lower() for x in want}
    a, b = iv.dec(v), Decimal(want)
    if a is None:
        return False
    return {">": a > b, "<": a < b, ">=": a >= b, "<=": a <= b}[rule]


def process(chain: list[dict[str, Any]], schema: en.Schema, rows: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Блоки над записями одного материала → (записи, отчёт по каждому блоку)."""
    rep = []
    for i, b in enumerate(chain):
        if b["type"] == "normalize":
            before = rows
            rows = normalize(b, rows)
            ch = [r["n"][b["field"]][-1] for r, o in zip(rows, before) if r is not o]
            rep.append({"i": i, "type": "normalize", "changed": len(ch), "sample": ch[:3]})
        elif b["type"] == "check":
            v = violations(b, schema, rows)
            rep.append({"i": i, "type": "check", "bad": sum(x["bad"] for x in v), "rules": v})
        else:
            continue
        rep[-1]["digest"] = src.digest([r["v"] for r in rows])[:12]
    return rows, rep


# ── Экспорт ─────────────────────────────────────────────────────────────────

PERSONAL = ("email", "phone")


def personal(schema: en.Schema) -> list[str]:
    """Поля с личными данными людей: в файл — только с явного согласия владельца."""
    return [f["id"] for f in schema["fields"] if f["type"] in PERSONAL]


def _safe(v: str) -> str:
    """Ячейка, которую табличный редактор принял бы за формулу, остаётся текстом."""
    return "'" + v if v[:1] in ("=", "+", "-", "@", "\t", "\r") and not re.fullmatch(r"[+\-]?\d+(\.\d+)?", v) else v


def export(fmt: str, head: list[str], rows: list[list[str]], full: Any) -> tuple[bytes, str]:
    if fmt == "json":
        return json.dumps(full, ensure_ascii=False, indent=1).encode(), "application/json"
    if fmt == "csv":
        buf = io.StringIO()
        w = csv.writer(buf, delimiter=";")
        w.writerow([_safe(h) for h in head])
        w.writerows([[_safe(c) for c in r] for r in rows])
        return b"\xef\xbb\xbf" + buf.getvalue().encode(), "text/csv"
    from openpyxl import Workbook
    wb = Workbook(write_only=True)
    ws = wb.create_sheet("Результат")
    bad = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
    for r in [head, *rows]:
        ws.append([bad.sub("", _safe(c)) for c in r])
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
