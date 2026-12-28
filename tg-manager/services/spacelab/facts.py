"""Память пространства: факты с источником и сроком, от которых зависят тексты.

В тексте пишут {{ключ}}, а не само значение. Тогда видно, на чём держится
каждый материал: устарел факт — известны все тексты, которые теперь неверны.
Система различает четыре состояния и никогда не подставляет догадку молча.
"""
from __future__ import annotations

import re
from datetime import date, timedelta
from typing import Any

from services.spacelab import registry as rg
from services.spacelab.model import SpaceError, node_title

REF_RE = re.compile(r"\{\{\s*([\w\-]{1,40})\s*\}\}")
KEY_RE = re.compile(r"^[\w\-]{1,40}$")
SOURCES = {"owner": "сказал владелец", "document": "из документа", "url": "со страницы",
           "guess": "предположение", "ai": "предложил ИИ"}
STATUS = {"known": "известно", "assumed": "предположение", "stale": "устарело", "missing": "нет данных"}
MAX_FACTS = 200


def clean(raw: dict[str, Any]) -> dict[str, Any]:
    key = str(raw.get("key") or "").strip().lower()
    if not KEY_RE.match(key):
        raise SpaceError("Ключ факта — одно слово: буквы, цифры, _ и дефис")
    value = str(raw.get("value") or "").replace("\x00", "").strip()
    if not value or len(value) > 1000:
        raise SpaceError("Значение факта — от 1 до 1000 знаков")
    if REF_RE.search(value):
        raise SpaceError("Факт не может ссылаться на другой факт")
    src = str(raw.get("source") or "owner")
    if src not in SOURCES:
        raise SpaceError("Неизвестный источник факта")
    ref = str(raw.get("ref") or "").strip()[:500]
    if src in ("document", "url") and not ref:
        raise SpaceError("Укажите документ или ссылку, откуда взят факт")
    if src == "url" and not re.match(r"^https?://\S+$", ref):
        raise SpaceError("Ссылка на источник должна начинаться с http:// или https://")
    try:
        days = max(0, min(int(raw.get("valid_days") or 0), 3650))
    except (TypeError, ValueError):
        raise SpaceError("Срок факта — число дней") from None
    return {"key": key, "value": value, "source": src, "ref": ref, "valid_days": days}


def status(fact: dict[str, Any] | None, today: date) -> str:
    if not fact:
        return "missing"
    if fact["source"] in ("guess", "ai"):
        return "assumed"
    if fact.get("valid_days") and fact["checked_on"] + timedelta(days=fact["valid_days"]) < today:
        return "stale"
    return "known"


def uses(space: dict[str, Any]) -> dict[str, list[tuple[str, str]]]:
    """Ключ факта → [(узел, поле)], где он упомянут."""
    out: dict[str, list[tuple[str, str]]] = {}
    for nid, n in space["nodes"].items():
        for f in rg.TYPES[n["type"]]["fields"]:
            v = n[f.key]
            text = "\n".join(map(str, v)) if isinstance(v, list) else v if isinstance(v, str) else ""
            for key in dict.fromkeys(k.lower() for k in REF_RE.findall(text)):
                out.setdefault(key, []).append((nid, f.key))
    return out


def report(space: dict[str, Any], facts: dict[str, dict[str, Any]], today: date) -> list[dict[str, Any]]:
    """Все факты, известные или только упомянутые, и что на них держится."""
    used = uses(space)
    out = []
    for key in sorted(set(facts) | set(used)):
        f, st = facts.get(key), status(facts.get(key), today)
        out.append({"key": key, "value": (f or {}).get("value", ""), "status": st, "status_label": STATUS[st],
                    "source": (f or {}).get("source", ""), "source_label": SOURCES.get((f or {}).get("source", ""), ""),
                    "ref": (f or {}).get("ref", ""), "valid_days": (f or {}).get("valid_days", 0),
                    "checked_on": f["checked_on"].isoformat() if f else None,
                    "revision": (f or {}).get("revision", 0),
                    "used_in": [{"id": i, "title": node_title(space, i)} for i in
                                dict.fromkeys(i for i, _ in used.get(key, []))]})
    return out


def render(text: str, facts: dict[str, dict[str, Any]]) -> str:
    """Подставить известные значения; неизвестная ссылка остаётся видна как есть."""
    return REF_RE.sub(lambda m: facts[m.group(1).lower()]["value"] if m.group(1).lower() in facts else m.group(0), text)
