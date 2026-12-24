"""Виртуальная фабрика: варианты конфигурации и отказы на синтетических ресурсах.

Модель проходит тот же путь, что и настоящий ресурс: факты складывает `passport.newer`, вывод делает
`readiness.assess`. Поэтому расхождение модели с продуктом — ошибка в одном месте, а не два разных мнения.
В Telegram и в базу модуль не обращается.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from services.resource_lifecycle import genome, passport, readiness

FAULTS = {
    "none": "Без сбоев",
    "creator_lost": "Потерян аккаунт-создатель",
    "address_taken": "Публичный адрес отклонён",
    "avatar_refused": "Аватар отклонён",
    "discussion_refused": "Группа обсуждения не привязана",
    "answer_lost": "Ответ Telegram потерян при оформлении",
    "restart": "Перезапуск посреди оформления",
    "ai_down": "ИИ недоступен",
    "resource_lost": "Ресурс заблокирован",
}
_T0 = datetime(2026, 1, 1, 12, tzinfo=timezone.utc)
_REFUSED = {"address_taken": ("public", "username"), "avatar_refused": ("avatar",),
            "discussion_refused": ("discussion",)}


def _observe(facts: dict, field: str, value, outcome: str, at: datetime, reason: str = "") -> None:
    new = passport.newer(facts.get(field), {"value": value, "outcome": outcome, "source": "Модель",
                                            "reason": reason, "at": at})
    if new is not None:
        facts[field] = new


def run(kind: str, values: dict, fault: str) -> dict:
    """Прожить создание, оформление, сбой и сверку одного синтетического ресурса."""
    facts: dict[str, dict] = {}
    wanted = [k for k, f in genome.FIELDS.items() if f.observed and kind in f.kinds and k in values]
    broken_off = False
    for step, field in enumerate(wanted):
        at = _T0 + timedelta(minutes=step)
        _observe(facts, field, None, "attempting", at)
        if fault == "restart" and step >= len(wanted) // 2:
            broken_off = True
            break
        if field in _REFUSED.get(fault, ()):
            _observe(facts, field, None, "refused", at, FAULTS[fault])
        elif fault == "answer_lost":
            _observe(facts, field, None, "unknown", at, "Ответ не получен")
        else:
            _observe(facts, field, values[field], "confirmed", at)
    now = _T0 + timedelta(hours=1)
    lost = fault == "resource_lost"
    if fault != "answer_lost" and not broken_off:
        # Суточная сверка: после потерянного ответа и перезапуска её ещё не было.
        for field in ("alive", "control"):
            _observe(facts, field, None if lost else True, "refused" if lost else "confirmed", now,
                     "Ресурс недоступен" if lost else "")
    creator_ok = fault != "creator_lost"
    backup = {"id": 2, "ok": True, "why": ""} if values.get("backup_admin") else None
    has_text = bool(values.get("templates")) or (bool(values.get("ai_share")) and fault != "ai_down")
    works = (creator_ok or backup) and not lost
    effective = dict(values)
    if fault == "ai_down":
        effective["ai_share"] = 0
    runtime = {"creator": {"id": 1, "ok": creator_ok, "why": "" if creator_ok else "Аккаунт потерян"},
               "backup": backup, "content": {"published": int(bool(has_text and works)), "approved": 0,
                                             "unconfirmed": 0}}
    return readiness.assess(kind, effective, facts, runtime, now)


def compare(kind: str, variants: list[dict], faults: list[str]) -> dict:
    """Таблица «вариант × отказ». variants: [{name, values}] — значения поверх умолчаний вида."""
    rows = []
    for v in variants:
        values = genome.values_of(genome.resolve(kind, [("resource", v["values"])]))
        cells = []
        for fault in faults:
            got = run(kind, values, fault)
            cells.append({"fault": fault, "verdict": got["verdict"], "label": got["label"],
                          "breaks": [{"title": r["title"], "why": r["why"]} for r in got["requirements"]
                                     if r["ok"] is not True]})
        rows.append({"name": v["name"], "conflicts": genome.conflicts(kind, values), "cells": cells,
                     "survives": sum(c["verdict"] == "ready" for c in cells if c["fault"] != "none"),
                     "of": sum(f != "none" for f in faults)})
    return {"faults": [{"key": f, "label": FAULTS[f]} for f in faults], "variants": rows}


def without_accounts(items: list[dict], lost: set[int], now: datetime) -> dict:
    """Что станет с настоящим парком, если пропадут эти аккаунты. Меняется копия: база и Telegram не трогаются."""
    counts = {"before": dict.fromkeys(readiness.VERDICTS, 0), "after": dict.fromkeys(readiness.VERDICTS, 0)}
    stopped, kept = [], []
    for item in items:
        run = item["runtime"]
        after = {**run, **{role: {**run[role], "ok": False, "why": f"аккаунт #{run[role]['id']} потерян (модель)"}
                           for role in ("creator", "backup") if run[role] and run[role]["id"] in lost}}
        got = readiness.assess(item["kind"], genome.values_of(item["config"]), item["facts"], after, now)
        counts["before"][item["assessment"]["verdict"]] += 1
        counts["after"][got["verdict"]] += 1
        if after == run or not _able(run):
            continue
        row = {"key": item["key"], "origin": item["origin"], "ref": str(item["ref"]), "title": item["title"]}
        (kept if _able(after) else stopped).append({**row, "by": next(iter(_able(after)), None)})
    return {**counts, "labels": readiness.VERDICTS, "stopped": stopped, "kept": kept}


def _able(runtime: dict) -> list[int]:
    return [a["id"] for a in (runtime["creator"], runtime["backup"]) if a and a["ok"]]


def load_by_account(items: list[dict]) -> list[dict]:
    """Сколько ресурсов ведёт аккаунт и сколько из них без него остановятся."""
    out: dict[int, dict] = {}
    for item in items:
        able = _able(item["runtime"])
        for acc in set(able):
            row = out.setdefault(acc, {"id": acc, "resources": 0, "alone": 0})
            row["resources"] += 1
            row["alone"] += len(set(able)) == 1
    return sorted(out.values(), key=lambda a: (-a["alone"], -a["resources"], a["id"]))
