"""Диагностика парка: от сотен симптомов к нескольким причинам.

Причина известна из требования (`cause`). Если у ресурса некому работать или он недоступен, непроверенные
свойства — следствие: они не показываются отдельной проблемой, пока не устранена причина.
"""
from __future__ import annotations

from datetime import datetime, timedelta

from services.resource_lifecycle import genome

_ROOT_TITLES = {"content:none": "Нечего публиковать", "content:empty": "Ещё ни одной публикации",
                "account:none": "Нет аккаунта-исполнителя", "backup": "Нет резервного администратора"}
_ACTION = {"repair": "Исправить в Telegram", "account": "Восстановить аккаунт", "draft": "Подготовить черновик",
           "override": "Изменить настройки", "verify": "Сверить с Telegram"}
_ORDER = {"not_ready": 0, "unknown": 1}
DRAFT_STALE = timedelta(days=30)


def problems(assessment: dict) -> list[dict]:
    """Проблемы одного ресурса без следствий."""
    bad = [r for r in assessment["requirements"] if r["ok"] is False]
    unsure = [r for r in assessment["requirements"] if r["ok"] is None]
    # Ресурс, которого нет: остальное чинить нечем и незачем.
    gone = [r for r in bad if r["key"] == "alive"]
    if gone:
        return gone
    out = list(bad)
    if unsure and not any(r["key"] == "executor" for r in bad):
        worst = next((r for r in unsure if r["probe"] is None), unsure[0])
        out.append({**worst, "cause": "unverified" if worst["probe"] else worst["cause"], "fix": "verify"})
    return out


def _title(cause: str, sample: dict) -> str:
    head, _, tail = cause.partition(":")
    if cause in _ROOT_TITLES:
        return _ROOT_TITLES[cause]
    if head == "account":
        return f"Аккаунт #{tail} не может работать"
    if cause == "unverified":
        return "Не сверено с Telegram"
    if head == "field" and tail in genome.FIELDS:
        return f"{genome.FIELDS[tail].label}: в Telegram не так, как задано"
    return sample["title"]


def root_causes(resources: list[dict]) -> list[dict]:
    """Сгруппировать проблемы парка по причине: сначала те, что держат больше ресурсов."""
    groups: dict[str, dict] = {}
    for r in resources:
        for p in problems(r["assessment"]):
            g = groups.setdefault(p["cause"], {
                "cause": p["cause"], "title": _title(p["cause"], p), "why": p["why"], "resources": [],
                "severity": "unknown" if p["ok"] is None else "not_ready",
                "action": p["fix"], "action_label": _ACTION.get(p["fix"] or "")})
            g["resources"].append(r["key"])
    return sorted(groups.values(), key=lambda g: (_ORDER[g["severity"]], -len(g["resources"]), g["cause"]))


def single_points(resources: list[dict]) -> list[dict]:
    """Аккаунты, потеря которых остановит ресурсы: исполнитель один, замены нет."""
    alone: dict[int, list[str]] = {}
    for r in resources:
        run = r["runtime"]
        able = [a["id"] for a in (run.get("creator"), run.get("backup")) if a and a["ok"]]
        if r["kind"] != "bot" and len(set(able)) == 1:
            alone.setdefault(able[0], []).append(r["key"])
    return [{"account": a, "resources": keys} for a, keys in
            sorted(alone.items(), key=lambda x: (-len(x[1]), x[0]))]


def draft_problem(draft: dict, context_hash: str, now: datetime) -> str | None:
    """Почему черновик устарел; None — всё в порядке."""
    if draft["status"] == "approved" and draft["context_hash"] != context_hash:
        return "После одобрения изменились назначение, тема или язык ресурса. Проверьте текст ещё раз"
    if draft["status"] == "draft" and now - draft["updated_at"] > DRAFT_STALE:
        return f"Не менялся больше {DRAFT_STALE.days} дн."
    return None
