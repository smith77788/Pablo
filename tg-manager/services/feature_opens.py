"""Какие функции люди находят, а какие почти никто.

Геном (functional_genome.json) знает, какие двери есть и как глубоко они
спрятаны, но не знает, ходят ли в них люди. Функция может быть на месте и при
этом никому не попадаться на глаза — так было с фото товара и с «Проверкой
номеров». Здесь копится второй сигнал: какие плитки «Разделов» и главной
владельцы открывали за последние 30 дней. Админ видит в «Статистике» плитки,
которые открывают реже всего, — кандидатов на дверь заметнее.

Мини-апп сообщает об открытии плитки не чаще раза в сутки на плитку.
Принимаются только вызовы плиток из генома.
"""
from __future__ import annotations

import functools
import json
import pathlib
import re

GENOME = pathlib.Path(__file__).resolve().parents[1] / "functional_genome.json"
WINDOW_DAYS = 30
DOOR_KINDS = ("catalogue_tile", "home_tile")


def _call(onclick: str) -> str:
    return re.sub(r"\s+", "", onclick or "").rstrip(";")


@functools.lru_cache(maxsize=1)
def doors() -> dict[str, dict]:
    """Вызов плитки → {title, where} из генома."""
    try:
        data = json.loads(GENOME.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    out: dict[str, dict] = {}
    for f in data.get("features", {}).values():
        if isinstance(f, dict) and f.get("kind") in DOOR_KINDS and f.get("entry") \
                and not f.get("retired"):
            out.setdefault(_call(f["entry"]), {"title": f.get("title", ""),
                                                "where": f.get("where", "")})
    return out


def validate(entry: object) -> str | None:
    """Вызов плитки в общем виде или None, если такой плитки нет."""
    if not isinstance(entry, str):
        return None
    e = _call(entry)
    return e if e in doors() else None


async def record(pool, owner_id: int, entry: str) -> None:
    await pool.execute(
        "INSERT INTO feature_opens (owner_id, entry) VALUES ($1, $2) "
        "ON CONFLICT (owner_id, entry) DO UPDATE "
        "SET last_at = now(), opens = feature_opens.opens + 1",
        int(owner_id), entry)


async def report(pool, limit: int) -> dict:
    """Плитки, которые реже всего открывают за WINDOW_DAYS дней.

    rarest — первые limit плиток по возрастанию числа владельцев (никем не
    открытые тоже), active — сколько владельцев открывали хоть что-то,
    total — сколько плиток в геноме.
    """
    rows = await pool.fetch(
        "SELECT entry, COUNT(*) AS owners FROM feature_opens "
        "WHERE last_at > now() - make_interval(days => $1) GROUP BY entry",
        WINDOW_DAYS)
    active = await pool.fetchval(
        "SELECT COUNT(DISTINCT owner_id) FROM feature_opens "
        "WHERE last_at > now() - make_interval(days => $1)", WINDOW_DAYS)
    seen = {r["entry"]: int(r["owners"]) for r in rows}
    allx = [{"title": d["title"], "where": d["where"], "owners": seen.get(e, 0)}
            for e, d in doors().items()]
    allx.sort(key=lambda x: (x["owners"], x["title"]))
    return {"rarest": allx[:int(limit)], "active": int(active or 0), "total": len(allx),
            "days": WINDOW_DAYS}
