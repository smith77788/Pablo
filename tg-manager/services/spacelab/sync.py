"""Проект и живое сообщество: замысел, запись в конфигурацию, правки мимо проекта.

Чужую правку здесь нельзя затереть молча: сообщество сверяется с точкой
последней синхронизации под блокировкой обеих строк.
"""
from __future__ import annotations

import json
from typing import Any

from services import community_builder as cb
from services import community_templates as ct
from services.spacelab import bridge, review
from services.spacelab import model as md
from services.spacelab.store import (
    MAIN, NotFound, _facts, _free_name, _head, _js, _move, _project, _today, _version, _write, lineage,
)


async def truth(conn: Any, owner: int, p: dict[str, Any], space: dict[str, Any], facts: dict[str, Any]) -> dict[str, Any]:
    """Замысел → записано в сообщество → подтверждено Telegram. По журналу
    развёртывания, а не по предположению: нет строки журнала — не подтверждено."""
    out: dict[str, Any] = {"community": None, "items": [], "counts": {}, "drift": False, "changed": True}
    if not p["community_id"]:
        return out
    com = await cb.get_community(conn, owner, p["community_id"])
    if not com or com["status"] == "archived":
        return out
    out["community"] = {"id": com["id"], "title": com["title"], "status": com["status"]}
    live = ct.validate_config(com["config"])
    out["drift"] = p["synced_config"] is not None and live != ct.validate_config(p["synced_config"])
    try:
        want = bridge.to_config(space, facts)
    except md.SpaceError as e:
        return {**out, "error": str(e)}
    out["changed"] = want != live
    ledger = await cb.deploy_items(conn, com["id"])
    saved = {i.key: i.hash for i in cb.build_items(live)}
    hashes = {i.key: i.hash for i in cb.build_items(want)}
    counts = {"idea": 0, "saved": 0, "live": 0, "stuck": 0}
    for it in cb.plan(want, ledger, chat_info=com["chat_info"]):
        state = ("live" if it["action"] == "skip" else "stuck" if it["action"] == "blocked" else
                 "saved" if saved.get(it["key"]) == hashes[it["key"]] else "idea")
        counts[state] += 1
        if state != "live":
            out["items"].append({"label": it["label"], "state": state, "note": it["reason"]})
    gone = [k for k, r in ledger.items() if k.startswith("topic:") and r["status"] == "done" and k not in hashes]
    # Развёртывание тем не удаляет — владелец должен об этом знать заранее.
    out["left_behind"] = [k.split(":", 1)[1] for k in gone]
    out["counts"], out["items"] = counts, out["items"][:120]
    return out


async def _no_open_pull(conn: Any, p: dict[str, Any], head_id: int) -> None:
    """Спорные правки из сообщества лежат черновиком — пока владелец не решил,
    что с ними делать, запись проекта их бы затёрла."""
    if not p["synced_version"] or p["synced_version"] in await lineage(conn, p["id"], head_id):
        return
    for b in await conn.fetch("SELECT name, head_id FROM sp_branches WHERE project_id=$1 AND name<>$2", p["id"], MAIN):
        if p["synced_version"] in await lineage(conn, p["id"], b["head_id"]):
            raise md.SpaceError(f"Сначала сведите или удалите черновик «{b['name']}»: в нём правки из сообщества")


async def apply(pool: Any, owner: int, pid: int, head_id: int, community_id: int | None) -> dict[str, Any]:
    """Записать основную версию в конфигурацию сообщества. В Telegram не ходит:
    группу меняет развёртывание, которое владелец запускает и подтверждает сам."""
    async with pool.acquire() as conn, conn.transaction():
        p = await _project(conn, owner, pid, lock=True)
        head = await _head(conn, pid, MAIN)
        if head["id"] != head_id:
            raise md.SpaceError("Проект изменился — посмотрите последнюю версию и примените её")
        facts, today = await _facts(conn, pid), await _today(conn)
        bad = review.errors(head["model"], facts, today)
        if bad:
            raise md.SpaceError("Сначала исправьте: " + "; ".join(f["title"] for f in bad[:3]))
        cid = p["community_id"] or community_id
        if not cid:
            raise md.SpaceError("Выберите сообщество")
        r = await conn.fetchrow("SELECT id, title, config FROM cb_communities WHERE id=$1 AND owner_id=$2 "
                                "AND status<>'archived' FOR UPDATE", cid, owner)
        if not r:
            raise NotFound("Сообщество не найдено")
        if not p["community_id"] and await conn.fetchval(
                "SELECT 1 FROM sp_projects WHERE community_id=$1 AND owner_id=$2 AND status='active' AND id<>$3", cid, owner, pid):
            raise md.SpaceError("У этого сообщества уже есть свой проект")
        await _no_open_pull(conn, p, head["id"])
        live = ct.validate_config(_js(r["config"]))
        if p["synced_config"] is not None and p["community_id"] and live != ct.validate_config(p["synced_config"]):
            raise md.SpaceError("В сообществе есть правки мимо проекта — сначала заберите их, иначе они пропадут")
        cfg = bridge.to_config(head["model"], facts)
        await conn.execute("UPDATE cb_communities SET config=$3::jsonb, title=$4, updated_at=now() WHERE id=$1 AND owner_id=$2",
                           cid, owner, json.dumps(cfg, ensure_ascii=False), (cfg["group"]["title"] or r["title"])[:128])
        await conn.execute("UPDATE sp_projects SET community_id=$2, synced_version=$3, synced_config=$4::jsonb, "
                           "synced_at=now(), updated_at=now() WHERE id=$1", pid, cid, head_id, json.dumps(cfg, ensure_ascii=False))
        return {"community_id": cid}


async def pull(pool: Any, owner: int, pid: int) -> dict[str, Any]:
    """Забрать правки, сделанные в сообществе мимо проекта, и свести с проектом."""
    async with pool.acquire() as conn, conn.transaction():
        p = await _project(conn, owner, pid, lock=True)
        com = await cb.get_community(conn, owner, p["community_id"]) if p["community_id"] else None
        if not com or p["synced_config"] is None:
            raise md.SpaceError("Проект ещё не связан с сообществом")
        base, head = await _version(conn, pid, p["synced_version"]), await _head(conn, pid, MAIN)
        await _no_open_pull(conn, p, head["id"])
        live = ct.validate_config(com["config"])
        theirs = bridge.pull(base["model"], p["synced_config"], live)
        both, conflicts = md.merge(base["model"], head["model"], theirs)
        own = await _write(conn, pid, theirs, parent=base, source="pull", reason="Правки из сообщества")
        await conn.execute("UPDATE sp_projects SET synced_version=$2, synced_config=$3::jsonb, synced_at=now() WHERE id=$1",
                           pid, own, json.dumps(live, ensure_ascii=False))
        if conflicts:
            name = await _free_name(conn, pid, "Из сообщества")
            await conn.execute("INSERT INTO sp_branches(project_id, name, head_id) VALUES($1,$2,$3)", pid, name, own)
            return {"merged": False, "branch": name, "conflicts": conflicts}
        if md.digest(both) != head["digest"]:
            vid = await _write(conn, pid, both, parent=head, source="merge", merged=own, reason="Правки из сообщества")
            await _move(conn, pid, MAIN, vid, both)
        return {"merged": True, "branch": MAIN, "conflicts": []}
