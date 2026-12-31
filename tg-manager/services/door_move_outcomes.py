"""Что люди делают с указателем «функция переехала».

Указатель (mini_app/screens/door_moves.js) показывается тем, кто ходил к
функции старым путём. Тесты доказывают, что он показывается кому надо, но не
доказывают, что он людям помогает. Здесь копится ответ: по каждому переезду —
сколько владельцев указатель увидели, сколько открыли функцию новой дверью и
сколько сняли «Понятно». Сводка видна админу на экране «Статистика».

Переезды выводит геном (functional_genome.json → door_moves). Исход по
переезду, которого в геноме нет, не записывается: ручка не принимает
произвольные строки.
"""
from __future__ import annotations

import functools
import json
import pathlib

OUTCOMES = ("shown", "opened", "dismissed")
GENOME = pathlib.Path(__file__).resolve().parents[1] / "functional_genome.json"


@functools.lru_cache(maxsize=1)
def known_moves() -> dict[str, dict]:
    """Переезды из генома: id → запись. Нет файла — нет переездов."""
    try:
        data = json.loads(GENOME.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {m["id"]: m for m in data.get("door_moves", []) if isinstance(m, dict) and m.get("id")}


def validate(move_id: object, outcome: object) -> str | None:
    """Причина отказа по-русски или None, если запись допустима."""
    if outcome not in OUTCOMES:
        return "Неизвестный исход указателя"
    if not isinstance(move_id, str) or move_id not in known_moves():
        return "Такого переезда нет"
    return None


async def record(pool, owner_id: int, move_id: str, outcome: str) -> bool:
    """Записать исход один раз. True — записали впервые."""
    row = await pool.fetchrow(
        "INSERT INTO door_move_outcomes (owner_id, move_id, outcome) VALUES ($1, $2, $3) "
        "ON CONFLICT DO NOTHING RETURNING owner_id",
        int(owner_id), move_id, outcome)
    return row is not None


async def report(pool) -> list[dict]:
    """По каждому переезду генома: показали, открыли, сняли (число владельцев)."""
    rows = await pool.fetch(
        "SELECT move_id, outcome, COUNT(*) AS n FROM door_move_outcomes "
        "GROUP BY move_id, outcome")
    counts: dict[str, dict[str, int]] = {}
    for r in rows:
        counts.setdefault(r["move_id"], {})[r["outcome"]] = int(r["n"])
    out = []
    for mid, m in known_moves().items():
        c = counts.get(mid, {})
        out.append({"id": mid, "title": m.get("title", ""), "to": m.get("to", ""),
                    **{k: c.get(k, 0) for k in OUTCOMES}})
    return out
