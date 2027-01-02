"""Версии конфигурации: сравнение, слияние правок и происхождение значения."""
from __future__ import annotations

from services.resource_lifecycle import genome

_ABSENT = object()


def diff(before: dict, after: dict) -> list[dict]:
    rows = []
    for key in genome.FIELDS:
        a, b = before.get(key), after.get(key)
        if a != b:
            rows.append({"field": key, "label": genome.FIELDS[key].label, "before": genome.show(key, a),
                         "after": genome.show(key, b)})
    return rows


def merge(base: dict, mine: dict, theirs: dict) -> tuple[dict, list[dict]]:
    """Трёхстороннее слияние по полям.

    base — версия, которую человек открыл; theirs — действующая; mine — что он сохраняет. Поля,
    изменённые только одной стороной, берутся с неё. Одно поле, изменённое обеими по-разному, —
    конфликт: он возвращается человеку, а не решается порядком сохранений.
    """
    merged: dict = {}
    clash: list[dict] = []
    for key in {**base, **mine, **theirs}:
        b, m, t = (side.get(key, _ABSENT) for side in (base, mine, theirs))
        if m == t or m == b:
            pick = t
        elif t == b:
            pick = m
        else:
            f = genome.FIELDS.get(key)
            clash.append({"field": key, "label": f.label if f else key,
                          "yours": genome.show(key, None if m is _ABSENT else m),
                          "current": genome.show(key, None if t is _ABSENT else t)})
            pick = t
        if pick is not _ABSENT:
            merged[key] = pick
    return merged, clash


def origin(revisions: list[dict], key: str) -> dict | None:
    """Версия, в которой поле получило своё нынешнее значение. revisions — от новых к старым."""
    if not revisions or key not in revisions[0]["values"]:
        return None
    current, found = revisions[0]["values"][key], revisions[0]
    for rev in revisions[1:]:
        if rev["values"].get(key) != current:
            break
        found = rev
    return {"rev": found["rev"], "at": found["at"], "note": found["note"]}
