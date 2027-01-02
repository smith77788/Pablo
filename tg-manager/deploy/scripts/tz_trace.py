#!/usr/bin/env python3
"""Трасса исходного ТЗ: каждое требование раздела, его состояние и место в коде.

Зачем. Исходное ТЗ (.botmother/*, 27.05.2026) однажды уже выпало из вида
агентов, и продукт месяцами уходил не туда. docs/INTENT.md вернул замысел
крупными пунктами; трасса держит его построчно: каждый пункт списков раздела
ТЗ записан в docs/TZ_TRACE_<раздел>.json со статусом done / partial / missing
и якорями — файлом и строкой, по которым видно, где это сделано.

--check падает, если:
- в разделе ТЗ появился пункт, которого нет в трассе (новое требование не
  может пройти мимо);
- у done или partial нет якоря, или якорь больше не находится в коде
  (сделанное не может пропасть молча);
- число done или partial опустилось ниже записанного пола (откат виден).
Пол поднимают вместе с правкой, которая делает пункт: --write-floor.

Без флагов печатает, что сделано и что осталось, — честную карту для владельца.
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
STATUSES = ("done", "partial", "missing", "refused")


def traces() -> list[Path]:
    return sorted((ROOT / "docs").glob("TZ_TRACE_*.json"))


def spec_bullets(spec: Path) -> dict[str, list[str]]:
    """Пункты списков под каждым заголовком раздела ТЗ, по порядку."""
    out: dict[str, list[str]] = {}
    section = None
    for line in spec.read_text(encoding="utf-8").splitlines():
        if line.startswith("#"):
            section = line.lstrip("#").strip()
            continue
        text = line.strip()
        if text.startswith("- ") and section:
            out.setdefault(section, []).append(text[2:].strip())
    return out


def problems(trace: dict) -> list[str]:
    bad: list[str] = []
    spec = ROOT / trace["spec"]
    if not spec.exists():
        return [f"нет файла ТЗ {trace['spec']}"]
    items = trace.get("items") or []
    have = {(i["section"], i["requirement"]) for i in items}
    skipped = set((trace.get("untraced_sections") or {}).keys())
    for section, bullets in spec_bullets(spec).items():
        if section in skipped:
            continue
        for b in bullets:
            if (section, b) not in have:
                bad.append(f"пункт ТЗ не в трассе: «{section}» → «{b}»")
    for i in items:
        st = i.get("status")
        name = f"«{i.get('section')}» → «{i.get('requirement')}»"
        if st not in STATUSES:
            bad.append(f"{name}: неизвестный статус {st!r}")
            continue
        anchors = i.get("anchors") or []
        if st in ("done", "partial") and not anchors:
            bad.append(f"{name}: {st} без якоря в коде")
        for a in anchors:
            path = ROOT / a["file"]
            if not path.exists():
                bad.append(f"{name}: якорь — нет файла {a['file']}")
            elif a["has"] not in path.read_text(encoding="utf-8", errors="replace"):
                bad.append(f"{name}: якорь «{a['has']}» пропал из {a['file']}")
    count = Counter(i.get("status") for i in items)
    for st, floor in (trace.get("floor") or {}).items():
        if count[st] < int(floor):
            bad.append(f"{st}: {count[st]} меньше пола {floor} — что-то сделанное откатилось")
    return bad


def report(trace: dict) -> str:
    count = Counter(i["status"] for i in trace["items"])
    lines = [f"{trace['spec']}: сделано {count['done']}, частично {count['partial']}, "
             f"нет {count['missing']} из {len(trace['items'])}"]
    for st in ("missing", "partial"):
        for i in trace["items"]:
            if i["status"] == st:
                pr = i.get("open_pr")
                tail = f" (в работе: PR {', '.join('#' + str(p) for p in pr)})" if pr else ""
                lines.append(f"  {'нет' if st == 'missing' else 'частично'}: {i['ru']}{tail}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--write-floor", action="store_true")
    args = ap.parse_args(argv)
    rc = 0
    for path in traces():
        trace = json.loads(path.read_text(encoding="utf-8"))
        if args.write_floor:
            count = Counter(i["status"] for i in trace["items"])
            trace["floor"] = {"done": count["done"], "partial": count["partial"]}
            path.write_text(json.dumps(trace, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        bad = problems(trace)
        if args.check:
            for b in bad:
                print(f"{path.name}: {b}")
            rc |= 1 if bad else 0
        else:
            print(report(trace))
    if args.check and not rc:
        print("трасса ТЗ сходится с кодом")
    return rc


if __name__ == "__main__":
    sys.exit(main())
