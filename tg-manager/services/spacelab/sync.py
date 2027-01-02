"""Проект и живое сообщество: замысел, запись в конфигурацию, правки мимо проекта.

Чужую правку здесь нельзя затереть молча: сообщество сверяется с точкой
последней синхронизации под блокировкой обеих строк.
"""
from __future__ import annotations

import json
from typing import Any

from services import community_builder as cb
from services import community_templates as ct
from services.op_status import is_in_flight, sql_error_reason
from services.spacelab import bridge, review
from services.spacelab import model as md
from services.spacelab.store import (
    MAIN, NotFound, _facts, _free_name, _head, _js, _move, _project, _today, _version, _write, lineage,
)


def template_key(pid: int) -> str:
    return f"space_{pid}"


def _same(a: dict[str, Any], b: dict[str, Any]) -> bool:
    """Одинаковы ли сообщества. Паспорт шаблона (ключ, название, вид) у группы,
    созданной из проекта, свой — это не правка владельца."""
    skip = {"key", "title", "kind", "description", "builtin"}
    return {k: v for k, v in a.items() if k not in skip} == {k: v for k, v in b.items() if k not in skip}


async def adopt(conn: Any, owner: int) -> None:
    """Группа, созданная из проекта, становится его сообществом.

    Создание идёт отдельной операцией и занимает минуты, поэтому связь ставится
    по ключу шаблона, когда сообщество уже появилось. Привязка к давно
    существующей группе настроек не меняет — её за свою не принимаем."""
    await conn.execute(
        """UPDATE sp_projects p SET community_id=c.id, updated_at=now()
           FROM (SELECT DISTINCT ON (template_key) id, template_key, created_at FROM cb_communities
                 WHERE owner_id=$1 AND status<>'archived' AND starts_with(template_key, 'space_')
                 ORDER BY template_key, created_at DESC) c
           WHERE p.owner_id=$1 AND p.status='active' AND p.kind='community' AND p.community_id IS NULL
             AND p.synced_config IS NOT NULL AND c.template_key='space_' || p.id AND c.created_at >= p.synced_at
             AND NOT EXISTS (SELECT 1 FROM sp_projects o WHERE o.owner_id=$1 AND o.status='active' AND o.community_id=c.id)""",
        owner)


async def _creating(conn: Any, owner: int, pid: int) -> dict[str, Any] | None:
    """Ход создания группы из этого проекта: последняя операция и её итог."""
    r = await conn.fetchrow(
        f"""SELECT id, status, {sql_error_reason()} AS reason, result FROM operation_queue
           WHERE owner_id=$1 AND op_type='community_create_group' AND params->>'template_key'=$2
             AND created_at > now() - interval '7 days' ORDER BY id DESC LIMIT 1""", owner, template_key(pid))
    if not r:
        return None
    res = _js(r["result"]) if r["result"] else {}
    return {"op": r["id"], "active": is_in_flight(r["status"]), "status": r["status"],
            "note": str((res or {}).get("summary") or r["reason"] or "")[:300]}


async def export(pool: Any, owner: int, pid: int) -> dict[str, Any]:
    """Проект → шаблон, из которого Конструктор сообществ создаст новую группу.

    Запоминаем ровно ту версию, что ушла в шаблон: с ней сверится новая группа."""
    async with pool.acquire() as conn, conn.transaction():
        await adopt(conn, owner)
        p = await _project(conn, owner, pid, lock=True)
        if p["kind"] != "community":
            raise md.SpaceError("Группу создают только из проекта сообщества")
        if p["community_id"]:
            raise md.SpaceError("У проекта уже есть сообщество")
        run = await _creating(conn, owner, pid)
        if run and run["active"]:
            raise md.SpaceError("Группа из этого проекта уже создаётся — дождитесь итога")
        head = await _head(conn, pid, MAIN)
        facts, today = await _facts(conn, pid), await _today(conn)
        bad = review.errors(head["model"], facts, today)
        if bad:
            raise md.SpaceError("Сначала исправьте: " + "; ".join(f["title"] for f in bad[:3]))
        cfg = bridge.to_config(head["model"], facts)
        t = await cb.save_template(conn, owner, cfg, key=template_key(pid), title=head["model"]["meta"]["title"])
        await conn.execute("UPDATE sp_projects SET synced_version=$2, synced_config=$3::jsonb, synced_at=now() WHERE id=$1",
                           pid, head["id"], json.dumps(cfg, ensure_ascii=False))
    return {**t, "title": cfg["group"]["title"], "lang": head["model"]["meta"]["lang"]}


async def truth(conn: Any, owner: int, p: dict[str, Any], space: dict[str, Any], facts: dict[str, Any]) -> dict[str, Any]:
    """Замысел → записано в сообщество → подтверждено Telegram. По журналу
    развёртывания, а не по предположению: нет строки журнала — не подтверждено."""
    out: dict[str, Any] = {"community": None, "items": [], "counts": {}, "drift": False, "changed": True}
    if not p["community_id"]:
        out["creating"] = await _creating(conn, owner, p["id"])
        return out
    com = await cb.get_community(conn, owner, p["community_id"])
    if not com or com["status"] == "archived":
        return out
    out["community"] = {"id": com["id"], "title": com["title"], "status": com["status"]}
    live = ct.validate_config(com["config"])
    out["drift"] = p["synced_config"] is not None and not _same(live, ct.validate_config(p["synced_config"]))
    try:
        want = bridge.to_config(space, facts)
    except md.SpaceError as e:
        return {**out, "error": str(e)}
    out["changed"] = not _same(want, live)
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
        if p["synced_config"] is not None and p["community_id"] and not _same(live, ct.validate_config(p["synced_config"])):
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
