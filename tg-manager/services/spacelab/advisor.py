"""Варианты улучшения с измеренной разницей. Чистые функции, без ИИ.

Каждый совет — готовый набор правок. Прежде чем показать, его применяют к
копии проекта и прогоняют проверку и двойника: владелец видит измеренное
последствие, а вариант, от которого людям стало хуже, не предлагается.
"""
from __future__ import annotations

from datetime import date
from typing import Any

from services.spacelab import check, review, twin
from services.spacelab import model as md
from services.spacelab import registry as rg


def score(space: dict[str, Any], facts: Any = None, today: date | None = None) -> dict[str, Any]:
    f = review.run(space, facts, today)
    s = twin.simulate(space)["summary"]
    return {"errors": sum(x["level"] == "error" for x in f), "warns": sum(x["level"] == "warn" for x in f),
            "reached": s["reached"], "goals": s["goals"], "lost": s["goals"] - s["reached"], "steps": s["steps"],
            "sections": s["sections"], "stopped": s["stopped"]}


def _repair(space: dict[str, Any], facts: Any, today: date | None, prefer_add: bool,
            rejected: set[str]) -> tuple[dict[str, Any], list[str]]:
    """Закрыть находки по одной, каждый раз проверяя, что не стало хуже."""
    cur, notes, tried = space, [], set(rejected)
    for _ in range(25):
        f = next((x for x in review.run(cur, facts, today) if x["fixes"] and x["key"] not in tried), None)
        if not f:
            break
        tried.add(f["key"])
        fixes = list(f["fixes"])
        if not prefer_add:
            fixes.sort(key=lambda x: sum(o["op"] == "add" for o in x["ops"]))
        for fix in fixes:
            nxt = md.apply(cur, fix["ops"])
            a, b = score(cur, facts, today), score(nxt, facts, today)
            if (b["errors"], b["lost"], b["warns"]) < (a["errors"], a["lost"], a["warns"]):
                cur = nxt
                notes.append(f"{fix['label']} — {f['title'].lower() if f['title'][0].isalpha() else f['title']}")
                break
    return cur, notes


def _compact(space: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """Убрать пустые разделы, которые не дают ничего своего."""
    cur, notes = space, []
    for sid, s in reversed(check.live_sections(space)):
        others = {c for i, x in check.live_sections(cur) if i != sid for c in rg.FUNCS[x["func"]].gives}
        if s["general"] or s["why"]["src"] in ("intent", "owner") or md.children(cur, "post", sid):
            continue
        if set(rg.FUNCS[s["func"]].gives) <= others:
            nxt = md.apply(cur, [{"op": "del", "id": sid}])
            if score(nxt)["lost"] <= score(cur)["lost"] and score(nxt)["errors"] <= score(cur)["errors"]:
                cur = nxt
                notes.append(f"Убрать «{s['title']}» — то же дают другие разделы, материалов в нём нет")
    return cur, notes


def _harden(space: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """Закрыть лазейки для спама, если это не мешает людям."""
    cur, notes = space, []
    for a in twin.simulate(space)["attacks"]:
        if a["ok"]:
            continue
        ops = [{"op": "set", "id": "guard", "field": a["field"], "value": True}]
        if a["field"] == "antiflood" and cur["nodes"]["guard"]["flood_count"] > 20:
            ops.append({"op": "set", "id": "guard", "field": "flood_count", "value": 7})
        nxt = md.apply(cur, ops)
        if score(nxt)["lost"] <= score(cur)["lost"] and score(nxt)["warns"] <= score(cur)["warns"]:
            cur = nxt
            notes.append(f"Включить: {a['by']} — {a['title'].lower()}")
        else:
            notes.append(f"Не включать: {a['by']} — помешает участникам")
    return cur, [x for x in notes] if cur is not space else []


def advise(space: dict[str, Any], facts: Any = None, today: date | None = None,
           rejected: set[str] | None = None) -> dict[str, Any]:
    """→ {now, options}. Отвергнутое владельцем второй раз не предлагается."""
    rejected = rejected or set()
    now = score(space, facts, today)
    fixed, fn = _repair(space, facts, today, True, rejected)
    lean, ln = _repair(space, facts, today, False, rejected)
    lean, cn = _compact(lean)
    safe, sn = _harden(fixed)
    drafts = [
        ("full", "Полный", "Всё, что обещано ролям, работает: недостающие разделы добавлены.", fixed, fn),
        ("lean", "Компактный", "Меньше разделов: вместо добавления — упростить и объединить.", lean, ln + cn),
        ("safe", "Защищённый", "Полный вариант и защита от спама там, где она не мешает людям.", safe, fn + sn),
    ]
    out: list[dict[str, Any]] = []
    seen = {md.digest(space)}
    before = twin.simulate(space)
    for key, title, idea, model, notes in drafts:
        d = md.digest(model)
        s = score(model, facts, today)
        people = twin.compare(before, twin.simulate(model))
        # Совет не имеет права ничего отнять у роли, даже если в сумме «стало лучше».
        # Ослабление защиты ради людей возможно, но владелец видит его в списке последствий.
        worse = s["errors"] > now["errors"] or any(p["kind"] == "lost" and not p.get("spam") for p in people)
        better = (any(s[k] < now[k] for k in ("errors", "warns", "sections")) or s["reached"] > now["reached"]
                  or s["stopped"] > now["stopped"] or (s["steps"] or 0) < (now["steps"] or 0))
        ident = f"option:{d}"      # по содержанию: тот же совет под другим именем — тот же
        if d in seen or worse or not better or ident in rejected:
            continue
        seen.add(d)
        out.append({"key": key, "id": ident, "title": title, "idea": idea, "notes": notes, "score": s,
                    "ops": md.diff(space, model), "changes": md.describe(space, model),
                    "people": people})
    return {"now": now, "options": out}
