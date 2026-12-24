"""Партия-разведчик: наименьший набор изменений, который проверяет все виды риска.

Обычная «канарейка» берёт первые N строк, и это чаще всего один город и один
аккаунт: остальные аккаунты, страны и типы впервые сталкиваются с Telegram уже
в большом запуске. Здесь партия подбирается как покрытие множества: каждый
аккаунт, страна, компонент и язык хотя бы раз встречаются в первой партии.
"""
from __future__ import annotations


def risks(change: dict) -> set[tuple[str, str]]:
    payload = change["payload"]
    return {("аккаунт", str(change["account"])), ("страна", change["country"] or "—"),
            ("компонент", change["component"]), ("язык", change["language"] or "—"),
            ("адрес", "есть" if payload["planned_username"] else "нет"),
            ("первый пост", "есть" if payload["first_post"] else "нет")}


def _covered(changes: list[dict]) -> set:
    return set().union(*(risks(c) for c in changes)) if changes else set()


def pick(changes: list[dict]) -> dict:
    """Жадное покрытие: на каждом шаге — изменение, открывающее больше нового."""
    left, chosen = _covered(changes), []
    pool = sorted(changes, key=lambda c: c["address"])
    while left:
        best = max(pool, key=lambda c: len(risks(c) & left))
        chosen.append(best)
        pool.remove(best)
        left -= risks(best)
    total = len(_covered(changes))
    naive = len(_covered(sorted(changes, key=lambda c: c["address"])[:len(chosen)]))
    return {"addresses": [c["address"] for c in chosen], "size": len(chosen), "of": len(changes),
            "risks": total, "naive_covers": naive,
            # Разведка осмысленна, пока она заметно меньше полного запуска.
            "useful": 0 < len(chosen) < len(changes)}
