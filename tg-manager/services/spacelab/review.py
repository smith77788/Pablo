"""Полная проверка проекта: договоры компонентов и проход ролей вместе.

Эксперимент (docs/SPACE_LAB.md) показал, что по отдельности каждый способ
пропускает поломки, которые видит другой, поэтому решение «можно применять»
принимается только по общему списку.
"""
from __future__ import annotations

from datetime import date
from typing import Any

from services.spacelab import check, twin


def run(space: dict[str, Any], facts: dict[str, dict[str, Any]] | None = None, today: date | None = None,
        known_refs: set[str] | None = None) -> list[dict[str, Any]]:
    a = check.run(space, facts, today, known_refs)
    # Причину, уже названную договором (права, удаление ссылок), второй раз не показываем.
    named = {f["code"] for f in a}
    extra = [f for f in twin.findings(space)
             if not (f["nodes"] == ["access"] and "nobody_can_write" in named)
             and not ("ссылкой" in f["title"] and "links_deleted" in named)]
    return sorted(a + extra, key=lambda x: x["level"] != "error")


def errors(space: dict[str, Any], facts: dict[str, dict[str, Any]] | None = None, today: date | None = None,
           known_refs: set[str] | None = None) -> list[dict[str, Any]]:
    return [f for f in run(space, facts, today, known_refs) if f["level"] == "error"]
