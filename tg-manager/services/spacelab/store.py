"""Версии, ветки и факты проектов в Postgres.

Версия неизменна. Запись идёт под блокировкой строки проекта и только если
ветка всё ещё указывает туда, откуда человек начал правку. Если её за это
время изменили с другого устройства, правки сводятся по полям; при настоящем
конфликте работа сохраняется отдельной веткой, а не теряется.
Каждый запрос скоупится владельцем: дверь одна — `_project`.
"""
from __future__ import annotations

import json
from datetime import date
from typing import Any

from services import community_builder as cb
from services import community_templates as ct
from services.spacelab import bridge, review, twin, workbench
from services.spacelab import facts as fc
from services.spacelab import model as md

MAIN = "main"
SOURCES = {"owner": "ваша правка", "intent": "по описанию", "ai": "предложил ИИ", "advisor": "принят совет",
           "merge": "слияние", "pull": "из сообщества", "undo": "отмена", "restore": "восстановление", "import": "импорт"}
MAX_PROJECTS = 100
MAX_VERSIONS = 2000
MAX_BRANCHES = 20


class NotFound(md.SpaceError):
    pass


def _js(v: Any) -> Any:
    return json.loads(v) if isinstance(v, str) else v


async def _project(conn: Any, owner: int, pid: int, *, lock: bool = False) -> dict[str, Any]:
    r = await conn.fetchrow(
        "SELECT * FROM sp_projects WHERE id=$1 AND owner_id=$2 AND status='active'" + (" FOR UPDATE" if lock else ""),
        pid, owner)
    if not r:
        raise NotFound("Проект не найден")
    d = dict(r)
    d["synced_config"] = _js(d["synced_config"])
    return d


async def _version(conn: Any, pid: int, vid: int | None) -> dict[str, Any]:
    r = await conn.fetchrow("SELECT * FROM sp_versions WHERE id=$1 AND project_id=$2", vid, pid)
    if not r:
        raise NotFound("Версия не найдена")
    d = dict(r)
    d["model"], d["changes"] = md.validate(_js(d["model"])), _js(d["changes"])
    return d


async def _head(conn: Any, pid: int, branch: str) -> dict[str, Any]:
    h = await conn.fetchval("SELECT head_id FROM sp_branches WHERE project_id=$1 AND name=$2", pid, branch)
    if not h:
        raise NotFound("Такого черновика нет")
    return await _version(conn, pid, h)


async def _facts(conn: Any, pid: int) -> dict[str, dict[str, Any]]:
    return {r["key"]: dict(r) for r in await conn.fetch("SELECT * FROM sp_facts WHERE project_id=$1", pid)}


async def _today(conn: Any) -> date:
    return await conn.fetchval("SELECT CURRENT_DATE")


async def _write(conn: Any, pid: int, space: dict[str, Any], *, parent: dict[str, Any] | None, source: str,
                 reason: str, merged: int | None = None) -> int:
    if await conn.fetchval("SELECT COUNT(*) FROM sp_versions WHERE project_id=$1", pid) >= MAX_VERSIONS:
        raise md.SpaceError("В проекте слишком много версий — начните новый проект из этого сообщества")
    changes = md.describe(parent["model"], space) if parent else []
    return await conn.fetchval(
        """INSERT INTO sp_versions(project_id, parent_id, merged_id, model, digest, source, reason, changes)
           VALUES($1,$2,$3,$4::jsonb,$5,$6,$7,$8::jsonb) RETURNING id""",
        pid, parent["id"] if parent else None, merged, json.dumps(space, ensure_ascii=False), md.digest(space),
        source, reason.strip()[:300], json.dumps(changes[:200], ensure_ascii=False))


async def _move(conn: Any, pid: int, branch: str, vid: int, space: dict[str, Any]) -> None:
    await conn.execute("UPDATE sp_branches SET head_id=$3 WHERE project_id=$1 AND name=$2", pid, branch, vid)
    await conn.execute("UPDATE sp_projects SET updated_at=now(), title=CASE WHEN $2 THEN $3 ELSE title END WHERE id=$1",
                       pid, branch == MAIN, (space["meta"]["title"] or "Без названия")[:128])


async def list_projects(pool: Any, owner: int) -> list[dict[str, Any]]:
    from services.spacelab import sync
    await sync.adopt(pool, owner)
    rows = await pool.fetch(
        """SELECT p.id, p.kind, p.title, p.community_id, p.updated_at, c.title AS community, c.status AS community_status,
                  (SELECT COUNT(*) FROM sp_versions v WHERE v.project_id=p.id) AS versions,
                  (SELECT COUNT(*) FROM sp_branches b WHERE b.project_id=p.id) - 1 AS drafts
           FROM sp_projects p LEFT JOIN cb_communities c ON c.id=p.community_id AND c.owner_id=p.owner_id
           WHERE p.owner_id=$1 AND p.status='active' ORDER BY p.updated_at DESC LIMIT $2""", owner, MAX_PROJECTS)
    return [{**dict(r), "updated_at": r["updated_at"].isoformat()} for r in rows]


async def create(pool: Any, owner: int, space: dict[str, Any], *, source: str, reason: str,
                 community_id: int | None = None, synced_config: dict[str, Any] | None = None) -> int:
    space = md.validate(space)
    async with pool.acquire() as conn, conn.transaction():
        # Предел считаем под блокировкой владельца: два нажатия не обходят его вдвоём.
        await conn.execute("SELECT pg_advisory_xact_lock(560, hashtext($1::text))", str(owner))
        if await conn.fetchval("SELECT COUNT(*) FROM sp_projects WHERE owner_id=$1 AND status='active'", owner) >= MAX_PROJECTS:
            raise md.SpaceError(f"Проектов уже {MAX_PROJECTS} — удалите ненужные")
        if community_id is not None:
            old = await conn.fetchval("SELECT id FROM sp_projects WHERE owner_id=$1 AND community_id=$2 AND status='active'",
                                      owner, community_id)
            if old:
                return old
        pid = await conn.fetchval(
            "INSERT INTO sp_projects(owner_id, kind, title, community_id) VALUES($1,$2,$3,$4) RETURNING id",
            owner, space["kind"], (space["meta"]["title"] or "Без названия")[:128], community_id)
        vid = await _write(conn, pid, space, parent=None, source=source, reason=reason)
        await conn.execute("INSERT INTO sp_branches(project_id, name, head_id) VALUES($1,$2,$3)", pid, MAIN, vid)
        if synced_config is not None:
            await conn.execute("UPDATE sp_projects SET synced_version=$2, synced_config=$3::jsonb, synced_at=now() WHERE id=$1",
                               pid, vid, json.dumps(synced_config, ensure_ascii=False))
        return pid


async def from_community(pool: Any, owner: int, community_id: int) -> int:
    com = await cb.get_community(pool, owner, community_id)
    if not com or com["status"] == "archived":
        raise NotFound("Сообщество не найдено")
    cfg = ct.validate_config(com["config"])
    space = bridge.from_config(cfg, why_text=f"из сообщества «{com['title']}»")
    return await create(pool, owner, space, source="import", reason=f"Проект из сообщества «{com['title']}»",
                        community_id=community_id, synced_config=cfg)


async def archive(pool: Any, owner: int, pid: int) -> None:
    res = await pool.execute("UPDATE sp_projects SET status='archived', updated_at=now() "
                             "WHERE id=$1 AND owner_id=$2 AND status='active'", pid, owner)
    if res != "UPDATE 1":
        raise NotFound("Проект не найден")


# ── Состояние ───────────────────────────────────────────────────────────────

def _refs(space: dict[str, Any]) -> set[str] | None:
    return workbench.refs() if space["kind"] == "workbench" else None


async def state(pool: Any, owner: int, pid: int, branch: str = MAIN) -> dict[str, Any]:
    from services.spacelab import sync       # sync пишет версии через этот модуль
    async with pool.acquire() as conn:
        await sync.adopt(conn, owner)
        p = await _project(conn, owner, pid)
        head = await _head(conn, pid, branch)
        facts, today = await _facts(conn, pid), await _today(conn)
        branches = await conn.fetch(
            "SELECT b.name, b.head_id, v.created_at FROM sp_branches b JOIN sp_versions v ON v.id=b.head_id "
            "WHERE b.project_id=$1 ORDER BY b.name<>'main', b.created_at", pid)
        space = head["model"]
        truth = await sync.truth(conn, owner, p, space, facts) if space["kind"] == "community" else None
    return {"id": pid, "kind": p["kind"], "branch": branch, "head": head["id"], "space": space, "truth": truth,
            "branches": [{"name": b["name"], "head": b["head_id"], "at": b["created_at"].isoformat()} for b in branches],
            "findings": review.run(space, facts, today, _refs(space)),
            "facts": fc.report(space, facts, today) if space["kind"] == "community" else []}


async def preview(pool: Any, owner: int, pid: int, branch: str, ops: Any) -> dict[str, Any]:
    """Последствия правок до сохранения: что изменится, для кого, какие проблемы появятся."""
    async with pool.acquire() as conn:
        await _project(conn, owner, pid)
        cur = (await _head(conn, pid, branch))["model"]
        facts, today = await _facts(conn, pid), await _today(conn)
    return consequences(cur, md.apply(cur, ops), facts, today)


def consequences(a: dict[str, Any], b: dict[str, Any], facts: Any, today: date) -> dict[str, Any]:
    old = {f["key"] for f in review.run(a, facts, today, _refs(a))}
    new = review.run(b, facts, today, _refs(b))
    return {"changes": md.describe(a, b),
            "people": twin.compare(twin.simulate(a), twin.simulate(b)) if a["kind"] == "community" else [],
            "problems": [f for f in new if f["key"] not in old],
            "solved": len(old - {f["key"] for f in new})}


# ── Запись ──────────────────────────────────────────────────────────────────

async def _free_name(conn: Any, pid: int, base: str) -> str:
    names = {r["name"] for r in await conn.fetch("SELECT name FROM sp_branches WHERE project_id=$1", pid)}
    if len(names) >= MAX_BRANCHES:
        raise md.SpaceError(f"Черновиков уже {MAX_BRANCHES} — удалите ненужные")
    i = 1
    while f"{base} {i}" in names:
        i += 1
    return f"{base} {i}"


async def commit(pool: Any, owner: int, pid: int, branch: str, head_id: int, change: Any, *, source: str = "owner",
                 reason: str = "") -> dict[str, Any]:
    """Записать правку. `change(model) -> model` применяется к версии, которую человек видел.

    → {head, merged, branch, conflicts}. Конфликт с параллельной правкой не
    теряет работу: она остаётся в отдельном черновике `branch`."""
    async with pool.acquire() as conn, conn.transaction():
        await _project(conn, owner, pid, lock=True)
        head = await _head(conn, pid, branch)
        seen = head if head["id"] == head_id else await _version(conn, pid, head_id)
        mine = change(seen["model"])
        if md.digest(mine) == seen["digest"]:
            return {"head": head["id"], "merged": False, "branch": branch, "conflicts": [], "same": True}
        if seen is head:
            vid = await _write(conn, pid, mine, parent=head, source=source, reason=reason)
            await _move(conn, pid, branch, vid, mine)
            return {"head": vid, "merged": False, "branch": branch, "conflicts": []}
        both, conflicts = md.merge(seen["model"], head["model"], mine)
        own = await _write(conn, pid, mine, parent=seen, source=source, reason=reason)
        if conflicts:
            name = await _free_name(conn, pid, "Моя правка")
            await conn.execute("INSERT INTO sp_branches(project_id, name, head_id) VALUES($1,$2,$3)", pid, name, own)
            return {"head": own, "merged": False, "branch": name, "conflicts": conflicts}
        vid = await _write(conn, pid, both, parent=head, source="merge", merged=own,
                           reason=(reason + " · " if reason else "") + "сведено с параллельной правкой")
        await _move(conn, pid, branch, vid, both)
        return {"head": vid, "merged": True, "branch": branch, "conflicts": []}


async def lineage(conn: Any, pid: int, vid: int) -> set[int]:
    """Версия и все, из которых она получена."""
    rows = await conn.fetch(
        """WITH RECURSIVE line(id) AS (
             SELECT $2::bigint UNION
             SELECT x.up FROM line l JOIN sp_versions v ON v.id=l.id AND v.project_id=$1
               CROSS JOIN LATERAL (VALUES (v.parent_id), (v.merged_id)) AS x(up) WHERE x.up IS NOT NULL)
           SELECT id FROM line""", pid, vid)
    return {r["id"] for r in rows}


async def _ancestor(conn: Any, pid: int, a: int, b: int) -> int:
    """Ближайшая общая версия двух веток (по обоим родителям)."""
    both = await lineage(conn, pid, a) & await lineage(conn, pid, b)
    if not both:
        raise md.SpaceError("У этих версий нет общего начала")
    return max(both)      # id растут, родитель всегда раньше потомка


async def branch_create(pool: Any, owner: int, pid: int, name: str, from_branch: str = MAIN) -> str:
    name = " ".join(str(name or "").split())[:60]
    if name == MAIN:
        raise md.SpaceError("Это имя занято основной версией")
    async with pool.acquire() as conn, conn.transaction():
        await _project(conn, owner, pid, lock=True)
        head = await _head(conn, pid, from_branch)
        auto = await _free_name(conn, pid, "Черновик")
        res = await conn.execute("INSERT INTO sp_branches(project_id, name, head_id) VALUES($1,$2,$3) ON CONFLICT DO NOTHING",
                                 pid, name or auto, head["id"])
        if res != "INSERT 0 1":
            raise md.SpaceError("Черновик с таким именем уже есть")
        return name or auto


async def branch_delete(pool: Any, owner: int, pid: int, name: str) -> None:
    if name == MAIN:
        raise md.SpaceError("Основную версию удалить нельзя")
    async with pool.acquire() as conn, conn.transaction():
        await _project(conn, owner, pid, lock=True)
        if await conn.execute("DELETE FROM sp_branches WHERE project_id=$1 AND name=$2", pid, name) != "DELETE 1":
            raise NotFound("Такого черновика нет")


async def branch_merge(pool: Any, owner: int, pid: int, src: str, dst: str, choose: dict[str, str],
                       save: bool, heads: list[int] | None = None) -> dict[str, Any]:
    """Свести черновик в другую ветку. save=False — только показать последствия.

    `heads` — версии обеих веток, которые человек видел при показе: сохранить
    можно лишь то, что он подтвердил."""
    if src == dst:
        raise md.SpaceError("Выберите две разные ветки")
    async with pool.acquire() as conn, conn.transaction():
        await _project(conn, owner, pid, lock=save)
        ours, theirs = await _head(conn, pid, dst), await _head(conn, pid, src)
        now = [ours["id"], theirs["id"]]
        base = await _version(conn, pid, await _ancestor(conn, pid, *now))
        both, conflicts = md.merge(base["model"], ours["model"], theirs["model"], choose)
        facts, today = await _facts(conn, pid), await _today(conn)
        out = {**consequences(ours["model"], both, facts, today), "conflicts": conflicts, "heads": now, "saved": False}
        # Поля сошлись, а смысл — нет: ошибка, которой не было ни в одной из версий.
        known = {f["key"] for m in (ours, theirs) for f in review.errors(m["model"], facts, today)}
        out["semantic"] = [f for f in review.errors(both, facts, today, _refs(both)) if f["key"] not in known]
        if not save:
            return out
        if heads != now:
            raise md.SpaceError("Пока вы смотрели, версии изменились — проверьте слияние ещё раз")
        if conflicts:
            raise md.SpaceError("Сначала решите спорные места")
        if base["id"] == theirs["id"]:
            return {**out, "saved": True, "head": ours["id"]}
        # Пишем версию, даже если модель не изменилась: это решение «оставить
        # своё», без него черновик считался бы нерассмотренным.
        vid = await _write(conn, pid, both, parent=ours, source="merge", merged=theirs["id"], reason=f"Принят «{src}»")
        await _move(conn, pid, dst, vid, both)
        return {**out, "saved": True, "head": vid}


async def history(pool: Any, owner: int, pid: int, branch: str) -> list[dict[str, Any]]:
    async with pool.acquire() as conn:
        await _project(conn, owner, pid)
        head = await conn.fetchval("SELECT head_id FROM sp_branches WHERE project_id=$1 AND name=$2", pid, branch)
        rows = await conn.fetch(
            """WITH RECURSIVE line AS (
                 SELECT v.*, 1 AS n FROM sp_versions v WHERE v.id=$2 AND v.project_id=$1
                 UNION ALL
                 SELECT v.*, l.n + 1 FROM sp_versions v JOIN line l ON v.id=l.parent_id WHERE v.project_id=$1 AND l.n<200)
               SELECT id, parent_id, merged_id, source, reason, changes, created_at FROM line ORDER BY id DESC""", pid, head)
    return [{**dict(r), "source_label": SOURCES.get(r["source"], ""), "changes": _js(r["changes"]),
             "created_at": r["created_at"].isoformat()} for r in rows]


async def undo(pool: Any, owner: int, pid: int, branch: str, head_id: int, vid: int) -> dict[str, Any]:
    """Отменить ОДНО старое решение, сохранив всё, что сделано после него."""
    async with pool.acquire() as conn:
        await _project(conn, owner, pid)
        v = await _version(conn, pid, vid)
        if not v["parent_id"]:
            raise md.SpaceError("Первую версию отменить нельзя")
        before = (await _version(conn, pid, v["parent_id"]))["model"]

    def change(cur: dict[str, Any]) -> dict[str, Any]:
        out, conflicts = md.merge(v["model"], cur, before)
        if conflicts:
            raise md.SpaceError("Отменить нельзя: позже изменено то же самое — " + "; ".join(c["label"] for c in conflicts[:4]))
        if md.digest(out) == md.digest(cur):
            raise md.SpaceError("Эта правка уже не действует: отменять нечего")
        return out

    return await commit(pool, owner, pid, branch, head_id, change, source="undo", reason=f"Отменено: {v['reason'] or 'правка'}")


async def back_ops(pool: Any, owner: int, pid: int, branch: str, vid: int) -> list[dict[str, Any]]:
    async with pool.acquire() as conn:
        await _project(conn, owner, pid)
        return md.diff((await _head(conn, pid, branch))["model"], (await _version(conn, pid, vid))["model"])


async def restore(pool: Any, owner: int, pid: int, branch: str, head_id: int, vid: int, node: str = "") -> dict[str, Any]:
    """Вернуть всю версию или один компонент из неё."""
    async with pool.acquire() as conn:
        await _project(conn, owner, pid)
        old = (await _version(conn, pid, vid))["model"]

    def change(cur: dict[str, Any]) -> dict[str, Any]:
        if not node:
            return old
        want = json.loads(json.dumps(cur))
        ids = [node] + [i for i, n in old["nodes"].items() if n["parent"] == node]
        if node not in old["nodes"]:
            raise md.SpaceError("В той версии такого компонента не было")
        for i in ids:
            want["nodes"][i] = old["nodes"][i]
        return md.validate(want)

    title = f"Возвращён «{md.node_title(old, node)}»" if node else "Возвращена прежняя версия"
    return await commit(pool, owner, pid, branch, head_id, change, source="restore", reason=title)


async def rejected(pool: Any, owner: int, pid: int) -> set[str]:
    async with pool.acquire() as conn:
        await _project(conn, owner, pid)
        return {r["ident"] for r in await conn.fetch("SELECT ident FROM sp_rejections WHERE project_id=$1", pid)}


async def reject(pool: Any, owner: int, pid: int, ident: str) -> None:
    async with pool.acquire() as conn:
        await _project(conn, owner, pid)
        await conn.execute("INSERT INTO sp_rejections(project_id, ident) VALUES($1,$2) ON CONFLICT DO NOTHING", pid, ident[:200])
