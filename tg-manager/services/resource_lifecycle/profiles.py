"""Профили фермы как общий слой настроек: частичная правка, версии, замена при удалении."""
from __future__ import annotations

from asyncpg import UniqueViolationError

from services.resource_lifecycle import genome, history, sources, store
from services.resource_lifecycle.store import LifecycleError

ORIGIN = "farm_profile"
_KEYS = (*sources.PROFILE_FIELDS, "templates")
_COLUMN_DEFAULTS = {"topic": "", "ai_prompt": "", "ai_share": 50, "preset": "medium", "schedule_days": 0,
                    "activity": "normal", "language": "ru"}


async def _current(conn, owner_id: int, pid: int) -> tuple[dict, dict]:
    row = await conn.fetchrow("SELECT * FROM farm_profiles WHERE id=$1 AND owner_id=$2 FOR UPDATE", pid, owner_id)
    if row is None:
        raise LifecycleError("Профиль не найден", 404)
    templates = await conn.fetch(
        "SELECT body FROM farm_templates WHERE profile_id=$1 AND owner_id=$2 ORDER BY id", pid, owner_id)
    return dict(row), sources.profile_layer({**dict(row), "templates": [t["body"] for t in templates]})


async def _head(conn, owner_id: int, pid: int, values: dict) -> dict:
    """Действующая версия. Правка мимо истории (или до неё) сначала сама становится версией."""
    past = await store.revisions(conn, owner_id, ORIGIN, pid, 1)
    if past and past[0]["values"] == values:
        return past[0]
    text = "Изменено вне истории" if past else "Настройки до начала истории"
    rev = await store.append(conn, owner_id, ORIGIN, pid, values, text)
    return {"rev": rev, "values": values}


async def _write(conn, owner_id: int, pid: int, values: dict, name: str) -> dict:
    v = {**_COLUMN_DEFAULTS, **values}
    row = await conn.fetchrow(
        """UPDATE farm_profiles SET name=$3, preset=$4, topic=$5, ai_prompt=$6, ai_share=$7, activity=$8,
                  schedule_days=$9, purpose=$10, language=$11, backup_admin=$12, updated_at=now()
            WHERE id=$1 AND owner_id=$2 RETURNING *""",
        pid, owner_id, name, v["preset"], v["topic"], v["ai_prompt"], v["ai_share"], v["activity"],
        v["schedule_days"], v.get("purpose"), v["language"], v.get("backup_admin"))
    kept = [r["body"] for r in await conn.fetch(
        "SELECT body FROM farm_templates WHERE profile_id=$1 AND owner_id=$2 ORDER BY id", pid, owner_id)]
    wanted = v.get("templates") or []
    if kept != wanted:
        await conn.execute("DELETE FROM farm_templates WHERE profile_id=$1 AND owner_id=$2", pid, owner_id)
        await conn.executemany("INSERT INTO farm_templates(owner_id, profile_id, body) VALUES($1,$2,$3)",
                               [(owner_id, pid, body) for body in wanted])
    return dict(row)


def _name(raw, fallback: str) -> str:
    if raw is None:
        return fallback
    text = str(raw).strip()
    if len(text) > 80:
        raise LifecycleError("Название профиля: не длиннее 80 символов")
    return text or fallback


async def save(pool, owner_id: int, pid: int | None, data: dict) -> dict:
    changes, errors = genome.clean({k: data[k] for k in _KEYS if k in data}, layer="profile")
    if errors:
        raise LifecycleError(". ".join(errors.values()))
    base_rev = data.get("base_rev")
    if base_rev is not None and type(base_rev) is not int:
        raise LifecycleError("Неверный номер версии")
    async with pool.acquire() as conn, conn.transaction():
        if pid is None:
            pid = await conn.fetchval("INSERT INTO farm_profiles(owner_id,name) VALUES($1,$2) RETURNING id",
                                      owner_id, _name(data.get("name"), "Профиль"))
            row = await _write(conn, owner_id, pid, genome.apply({}, changes), _name(data.get("name"), "Профиль"))
            _, values = await _current(conn, owner_id, pid)
            return {"row": row, "merged": False,
                    "rev": await store.append(conn, owner_id, ORIGIN, pid, values, "Профиль создан")}
        await store.lock(conn, owner_id, ORIGIN, pid)
        row, values = await _current(conn, owner_id, pid)
        head = await _head(conn, owner_id, pid, values)
        opened = values
        if base_rev and base_rev != head["rev"]:
            opened = await store.revision(conn, owner_id, ORIGIN, pid, base_rev)
        target, merged = await store.reconcile(conn, owner_id, ORIGIN, pid, head,
                                               genome.apply(opened, changes), base_rev or None)
        saved = await _write(conn, owner_id, pid, target, _name(data.get("name"), row["name"]))
        _, after = await _current(conn, owner_id, pid)
        rev = head["rev"]
        if after != values:
            rev = await store.append(conn, owner_id, ORIGIN, pid, after, "Правка профиля")
        return {"row": saved, "rev": rev, "merged": merged}


async def restore(pool, owner_id: int, pid: int, rev: int, base_rev: int) -> dict:
    async with pool.acquire() as conn, conn.transaction():
        await store.lock(conn, owner_id, ORIGIN, pid)
        row, values = await _current(conn, owner_id, pid)
        head = await _head(conn, owner_id, pid, values)
        if head["rev"] != base_rev:
            raise LifecycleError("Профиль изменился. Обновите историю и сравните версии ещё раз", 409)
        old = await store.revision(conn, owner_id, ORIGIN, pid, rev)
        if old == values:
            return {"rev": head["rev"], "changed": False}
        await _write(conn, owner_id, pid, old, row["name"])
        _, after = await _current(conn, owner_id, pid)
        return {"rev": await store.append(conn, owner_id, ORIGIN, pid, after, f"Восстановлена версия {rev}"),
                "changed": True}


async def timeline(pool, owner_id: int, pid: int) -> dict:
    async with pool.acquire() as conn, conn.transaction():
        await store.lock(conn, owner_id, ORIGIN, pid)
        row, values = await _current(conn, owner_id, pid)
        await _head(conn, owner_id, pid, values)
        past = await store.revisions(conn, owner_id, ORIGIN, pid, store.REVISIONS_SHOWN + 1)
        used = await conn.fetchval(
            "SELECT count(*) FROM farm_resources WHERE owner_id=$1 AND profile_id=$2 "
            "AND status IN ('warming','ready','reserved')", owner_id, pid)
    return {"id": pid, "name": row["name"], "resources": used, "revisions": [
        {"rev": r["rev"], "note": r["note"], "at": r["at"],
         "changes": history.diff(past[i + 1]["values"] if i + 1 < len(past) else {}, r["values"])}
        for i, r in enumerate(past[:store.REVISIONS_SHOWN])]}


async def remove(pool, owner_id: int, pid: int, move_to: int | None = None) -> dict:
    """Удалить профиль. Если он ведёт ресурсы или задания, нужна замена: иначе их настройки сменились бы молча."""
    async with pool.acquire() as conn, conn.transaction():
        for ref in sorted({pid, move_to or pid}):
            await store.lock(conn, owner_id, ORIGIN, ref)
        row, _ = await _current(conn, owner_id, pid)
        refs = [r["id"] for r in await conn.fetch(
            "SELECT id FROM farm_resources WHERE owner_id=$1 AND profile_id=$2 "
            "AND status IN ('creating','warming','ready','reserved') FOR UPDATE", owner_id, pid)]
        jobs = await conn.fetchval("SELECT count(*) FROM farm_create_jobs WHERE owner_id=$1 AND profile_id=$2 "
                                   "AND status IN ('active','paused')", owner_id, pid)
        if (refs or jobs) and move_to is None:
            raise LifecycleError(f"Профиль ведёт ресурсов: {len(refs)}, заданий на создание: {jobs}. "
                                 "Выберите профиль, который их примет", 409)
        if move_to is not None:
            if move_to == pid:
                raise LifecycleError("Выберите другой профиль")
            heir, _ = await _current(conn, owner_id, move_to)
            await conn.execute("UPDATE farm_resources SET profile_id=$3 WHERE owner_id=$1 AND profile_id=$2",
                               owner_id, pid, move_to)
            await conn.execute("UPDATE farm_create_jobs SET profile_id=$3 WHERE owner_id=$1 AND profile_id=$2",
                               owner_id, pid, move_to)
            own = await store.overrides(conn, owner_id, "farm", refs)
            try:
                for ref in refs:
                    await store.append(conn, owner_id, "farm", ref, own.get(ref, {"values": {}})["values"],
                                       f"Профиль «{row['name']}» заменён на «{heir['name']}»")
            except UniqueViolationError:
                raise LifecycleError("Настройки одного из ресурсов меняются прямо сейчас. Повторите", 409) from None
        await conn.execute("DELETE FROM farm_profiles WHERE id=$1 AND owner_id=$2", pid, owner_id)
    return {"moved": len(refs) if move_to is not None else 0}


async def effective(pool, owner_id: int, resource: dict, profile: dict | None) -> dict:
    """Профиль, с которым исполнитель ведёт именно этот ресурс: общий слой плюс его собственные настройки."""
    own = (await store.overrides(pool, owner_id, "farm", [resource["id"]])).get(resource["id"])
    if not own:
        return profile or {}
    top = {k: v for k, v in own["values"].items() if k in _KEYS}
    return {**(profile or {}), **top}
