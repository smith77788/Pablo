"""Хранение фактов проекта: текущее значение, номер редакции и история."""
from __future__ import annotations

from typing import Any

from services.spacelab import facts as fc
from services.spacelab import model as md
from services.spacelab.store import NotFound, _facts, _project, _today


async def fact_set(pool: Any, owner: int, pid: int, raw: dict[str, Any]) -> dict[str, Any]:
    f = fc.clean(raw)
    async with pool.acquire() as conn, conn.transaction():
        await _project(conn, owner, pid, lock=True)
        have = await _facts(conn, pid)
        if f["key"] not in have and len(have) >= fc.MAX_FACTS:
            raise md.SpaceError(f"Фактов уже {fc.MAX_FACTS}")
        old = have.get(f["key"])
        same = bool(old) and all(old[k] == f[k] for k in ("value", "source", "ref"))
        await conn.execute(
            """INSERT INTO sp_facts(project_id, key, value, source, ref, valid_days) VALUES($1,$2,$3,$4,$5,$6)
               ON CONFLICT (project_id, key) DO UPDATE SET value=EXCLUDED.value, source=EXCLUDED.source, ref=EXCLUDED.ref,
                 valid_days=EXCLUDED.valid_days, checked_on=CURRENT_DATE, revision=sp_facts.revision+1""",
            pid, f["key"], f["value"], f["source"], f["ref"], f["valid_days"])
        await conn.execute("INSERT INTO sp_fact_log(project_id, key, action, value, source, ref) VALUES($1,$2,$3,$4,$5,$6)",
                           pid, f["key"], "confirm" if same else "set", f["value"], f["source"], f["ref"])
    return f


async def fact_delete(pool: Any, owner: int, pid: int, key: str) -> None:
    async with pool.acquire() as conn, conn.transaction():
        await _project(conn, owner, pid, lock=True)
        if await conn.execute("DELETE FROM sp_facts WHERE project_id=$1 AND key=$2", pid, key) != "DELETE 1":
            raise NotFound("Факт не найден")
        await conn.execute("INSERT INTO sp_fact_log(project_id, key, action) VALUES($1,$2,'delete')", pid, key)


async def fact_history(pool: Any, owner: int, pid: int, key: str) -> list[dict[str, Any]]:
    async with pool.acquire() as conn:
        await _project(conn, owner, pid)
        rows = await conn.fetch("SELECT action, value, source, ref, created_at FROM sp_fact_log "
                                "WHERE project_id=$1 AND key=$2 ORDER BY id DESC LIMIT 50", pid, key)
    return [{**dict(r), "source_label": fc.SOURCES.get(r["source"], ""), "created_at": r["created_at"].isoformat()} for r in rows]


async def current(pool: Any, owner: int, pid: int) -> tuple[dict[str, dict[str, Any]], Any]:
    """Факты и сегодняшняя дата по часам базы — для проверки и подстановки."""
    async with pool.acquire() as conn:
        await _project(conn, owner, pid)
        return await _facts(conn, pid), await _today(conn)
