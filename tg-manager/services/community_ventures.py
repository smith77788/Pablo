"""Venture Engine — проекты участников: от идеи до команды и вех.

Проект ведёт его автор (lead). Он объявляет нужные роли; участники подают
заявку на роль, автор принимает или отклоняет — роль закрывается ровно одним
человеком (условный UPDATE), остальные живые заявки на неё отклоняются.
Принятый участник получает в графе связь «участвует» с проектом.

Кандидатов на открытые роли подбирает граф (навыки и услуги участников), и
для других участников — только из тех, кто открыт к знакомствам.

Прогресс измеряется вехами с подтверждением («что сделано»), а не словами:
этап проекта меняет автор или администрация, каждое изменение — в ленте.
"""
from __future__ import annotations

from datetime import date, datetime
from typing import Any, Optional

import asyncpg

from services import community_graph as cg

STAGES = {"idea": "Идея", "validation": "Проверка спроса", "mvp": "Первая версия", "launch": "Запуск",
          "growth": "Рост", "closed": "Закрыт"}
APP_STATUSES = {"pending": "Ждёт решения", "accepted": "Принята", "declined": "Отклонена",
                "withdrawn": "Отозвана"}
MAX_OPEN_PER_LEAD = 3
STALE_DAYS = 30


def _out(r: Any) -> dict[str, Any]:
    return {k: (v.isoformat() if isinstance(v, (datetime, date)) else v) for k, v in dict(r).items()}


def app_callback(action: str, app_id: int) -> str:
    """Кнопка автора проекта; её же разбирает `CbVentureAppCb` в боте."""
    return f"cbva:{action}:{int(app_id)}"


async def _event(conn: Any, venture_id: int, actor: str, kind: str, note: str = "") -> None:
    await conn.execute("INSERT INTO cb_venture_events(venture_id, actor, kind, note) VALUES($1,$2,$3,$4)",
                       venture_id, actor[:80], kind, (note or "")[:500])


async def create_venture(pool: asyncpg.Pool, community_id: int, *, lead_tg: int, title: str, problem: str = "",
                         roles: Optional[list[str]] = None, visibility: str = "members") -> dict[str, Any]:
    title = (title or "").strip()[:200]
    if not title:
        raise ValueError("Нужно название проекта")
    if visibility not in ("public", "members", "admins"):
        visibility = "members"
    m = await pool.fetchrow("SELECT banned FROM cb_members WHERE community_id=$1 AND tg_user_id=$2",
                            community_id, int(lead_tg))
    if not m or m["banned"]:
        raise ValueError("Проект может завести только участник сообщества")
    open_cnt = int(await pool.fetchval(
        "SELECT COUNT(*) FROM cb_ventures WHERE community_id=$1 AND lead_tg=$2 AND stage<>'closed'",
        community_id, int(lead_tg)) or 0)
    if open_cnt >= MAX_OPEN_PER_LEAD:
        raise ValueError(f"У вас уже {MAX_OPEN_PER_LEAD} открытых проекта — закройте один, чтобы начать новый")
    roles = [r for r in (roles or []) if r.strip()][:12]
    ent = await cg.add_entity(pool, community_id, kind="project", title=title, owner_tg_user_id=int(lead_tg),
                              description=problem[:1000], attrs={"roles": roles}, visibility=visibility)
    async with pool.acquire() as conn:
        async with conn.transaction():
            v = await conn.fetchrow(
                """INSERT INTO cb_ventures(community_id, entity_id, lead_tg, title, problem, visibility)
                   VALUES($1,$2,$3,$4,$5,$6) RETURNING *""",
                community_id, ent.get("id"), int(lead_tg), title, (problem or "").strip()[:2000], visibility)
            for r in roles:
                await conn.execute("INSERT INTO cb_venture_roles(venture_id, title) VALUES($1,$2)",
                                   v["id"], r.strip()[:80])
            await _event(conn, v["id"], f"автор {int(lead_tg)}", "created", title)
    return await get_venture(pool, community_id, v["id"]) or {}


async def _can_manage(pool: asyncpg.Pool, community_id: int, venture_id: int, actor_tg: Optional[int]) -> bool:
    """Автор проекта или (actor_tg=None) владелец сообщества из мини-аппа."""
    if actor_tg is None:
        return bool(await pool.fetchval("SELECT 1 FROM cb_ventures WHERE id=$1 AND community_id=$2",
                                        int(venture_id), community_id))
    return bool(await pool.fetchval("SELECT 1 FROM cb_ventures WHERE id=$1 AND community_id=$2 AND lead_tg=$3",
                                    int(venture_id), community_id, int(actor_tg)))


def _actor(actor_tg: Optional[int]) -> str:
    return "администрация" if actor_tg is None else f"автор {int(actor_tg)}"


async def set_stage(pool: asyncpg.Pool, community_id: int, venture_id: int, stage: str, *,
                    actor_tg: Optional[int] = None, note: str = "") -> Optional[dict[str, Any]]:
    if stage not in STAGES:
        raise ValueError("Неизвестный этап")
    if not await _can_manage(pool, community_id, venture_id, actor_tg):
        return None
    async with pool.acquire() as conn:
        async with conn.transaction():
            r = await conn.fetchrow(
                "UPDATE cb_ventures SET stage=$3, updated_at=now() WHERE id=$1 AND community_id=$2 AND stage<>$3 "
                "RETURNING stage", int(venture_id), community_id, stage)
            if not r:
                return await get_venture(pool, community_id, venture_id)
            await _event(conn, int(venture_id), _actor(actor_tg), "stage", STAGES[stage] + (f": {note}" if note else ""))
            if stage == "closed":
                await conn.execute("UPDATE cb_venture_applications SET status='declined', decided_at=now() "
                                   "WHERE venture_id=$1 AND status='pending'", int(venture_id))
    return await get_venture(pool, community_id, venture_id)


async def add_role(pool: asyncpg.Pool, community_id: int, venture_id: int, title: str, *,
                   actor_tg: Optional[int] = None) -> Optional[dict[str, Any]]:
    title = (title or "").strip()[:80]
    if not title:
        raise ValueError("Назовите роль")
    if not await _can_manage(pool, community_id, venture_id, actor_tg):
        return None
    r = await pool.fetchrow("INSERT INTO cb_venture_roles(venture_id, title) VALUES($1,$2) RETURNING *",
                            int(venture_id), title)
    return _out(r)


async def apply(pool: asyncpg.Pool, community_id: int, venture_id: int, *, tg_user_id: int,
                role_id: Optional[int] = None, role_title: str = "", note: str = "") -> dict[str, Any]:
    """Заявка на роль. Роль — по id или по началу названия."""
    v = await pool.fetchrow("SELECT * FROM cb_ventures WHERE id=$1 AND community_id=$2", int(venture_id), community_id)
    if not v or v["stage"] == "closed":
        raise ValueError("Проект не найден или закрыт")
    if v["visibility"] == "admins":
        raise ValueError("Проект не набирает команду открыто")
    if int(v["lead_tg"]) == int(tg_user_id):
        raise ValueError("Это ваш проект — роли закрывает автор, а не заявка")
    m = await pool.fetchrow("SELECT banned FROM cb_members WHERE community_id=$1 AND tg_user_id=$2",
                            community_id, int(tg_user_id))
    if not m or m["banned"]:
        raise ValueError("Подать заявку может только участник сообщества")
    roles = await pool.fetch("SELECT * FROM cb_venture_roles WHERE venture_id=$1 AND status='open' ORDER BY id",
                             v["id"])
    role = None
    if role_id:
        role = next((r for r in roles if r["id"] == int(role_id)), None)
    elif role_title.strip():
        want = cg.norm(role_title)
        role = next((r for r in roles if cg.norm(r["title"]).startswith(want) or want in cg.norm(r["title"])), None)
    elif len(roles) == 1:
        role = roles[0]
    if not role:
        open_titles = ", ".join(r["title"] for r in roles) or "открытых ролей нет"
        raise ValueError(f"Такой открытой роли нет. Открыты: {open_titles}")
    try:
        a = await pool.fetchrow(
            """INSERT INTO cb_venture_applications(venture_id, role_id, tg_user_id, note)
               VALUES($1,$2,$3,$4) RETURNING *""", v["id"], role["id"], int(tg_user_id), (note or "").strip()[:500])
    except asyncpg.UniqueViolationError:
        raise ValueError("Вы уже подали заявку на эту роль — ждите решения автора") from None
    out = _out(a)
    out.update({"venture_title": v["title"], "role_title": role["title"], "lead_tg": int(v["lead_tg"])})
    return out


async def decide(pool: asyncpg.Pool, app_id: int, *, accept: bool, by_tg: Optional[int] = None,
                 community_id: Optional[int] = None) -> Optional[dict[str, Any]]:
    """Решение автора (by_tg) или администрации (community_id). Роль занимает
    ровно один человек: роль переводится в 'filled' условным UPDATE."""
    a = await pool.fetchrow(
        """SELECT a.*, v.lead_tg, v.community_id, v.title AS venture_title, v.entity_id, r.title AS role_title
           FROM cb_venture_applications a JOIN cb_ventures v ON v.id=a.venture_id
           JOIN cb_venture_roles r ON r.id=a.role_id WHERE a.id=$1""", int(app_id))
    if not a:
        return None
    if by_tg is not None and int(a["lead_tg"]) != int(by_tg):
        return None
    if community_id is not None and int(a["community_id"]) != int(community_id):
        return None
    try:
        r = await _decide_tx(pool, a, int(app_id), accept, by_tg)
    except _Rollback:
        return None
    if not r:
        return None
    out = _out(r)
    out.update({"venture_title": a["venture_title"], "role_title": a["role_title"],
                "community_id": int(a["community_id"]), "lead_tg": int(a["lead_tg"])})
    return out


async def _decide_tx(pool: asyncpg.Pool, a: Any, app_id: int, accept: bool, by_tg: Optional[int]) -> Any:
    async with pool.acquire() as conn:
        async with conn.transaction():
            if accept:
                role = await conn.fetchrow(
                    "UPDATE cb_venture_roles SET status='filled', filled_by_tg=$2 WHERE id=$1 AND status='open' "
                    "RETURNING id", a["role_id"], a["tg_user_id"])
                if not role:
                    raise _Rollback()
            r = await conn.fetchrow(
                "UPDATE cb_venture_applications SET status=$2, decided_at=now() WHERE id=$1 AND status='pending' "
                "RETURNING *", int(app_id), "accepted" if accept else "declined")
            if not r:
                raise _Rollback()
            if accept:
                await conn.execute(
                    "UPDATE cb_venture_applications SET status='declined', decided_at=now() "
                    "WHERE role_id=$1 AND status='pending' AND id<>$2", a["role_id"], int(app_id))
                await _event(conn, a["venture_id"], _actor(by_tg), "joined",
                             f"{a['role_title']}: участник {int(a['tg_user_id'])}")
                mid = await conn.fetchval("SELECT id FROM cb_entities WHERE community_id=$1 AND kind='member' "
                                          "AND owner_tg_user_id=$2", a["community_id"], a["tg_user_id"])
                if mid and a["entity_id"]:
                    await cg.link(conn, int(a["community_id"]), mid, int(a["entity_id"]), "participates",
                                  provenance="verified", note=a["role_title"])
    return r


class _Rollback(Exception):
    """Заявку уже решили: откатить занятие роли вместе с транзакцией."""


async def add_milestone(pool: asyncpg.Pool, community_id: int, venture_id: int, title: str, *,
                        due: Optional[date] = None, actor_tg: Optional[int] = None) -> Optional[dict[str, Any]]:
    title = (title or "").strip()[:200]
    if not title:
        raise ValueError("Опишите веху")
    if not await _can_manage(pool, community_id, venture_id, actor_tg):
        return None
    r = await pool.fetchrow("INSERT INTO cb_venture_milestones(venture_id, title, due_date) VALUES($1,$2,$3) "
                            "RETURNING *", int(venture_id), title, due)
    return _out(r)


async def complete_milestone(pool: asyncpg.Pool, community_id: int, milestone_id: int, *, evidence: str,
                             actor_tg: Optional[int] = None) -> Optional[dict[str, Any]]:
    """Веха закрывается только с подтверждением — что именно сделано."""
    evidence = (evidence or "").strip()[:1000]
    if len(evidence) < 5:
        raise ValueError("Напишите, что именно сделано — ссылка, цифра или результат")
    ms = await pool.fetchrow("SELECT m.venture_id FROM cb_venture_milestones m JOIN cb_ventures v ON v.id=m.venture_id "
                             "WHERE m.id=$1 AND v.community_id=$2", int(milestone_id), community_id)
    if not ms or not await _can_manage(pool, community_id, ms["venture_id"], actor_tg):
        return None
    async with pool.acquire() as conn:
        async with conn.transaction():
            r = await conn.fetchrow("UPDATE cb_venture_milestones SET done_at=now(), evidence=$2 "
                                    "WHERE id=$1 AND done_at IS NULL RETURNING *", int(milestone_id), evidence)
            if not r:
                return None
            await _event(conn, ms["venture_id"], _actor(actor_tg), "milestone", f"{r['title']}: {evidence}")
            await conn.execute("UPDATE cb_ventures SET updated_at=now() WHERE id=$1", ms["venture_id"])
    return _out(r)


async def get_venture(pool: asyncpg.Pool, community_id: int, venture_id: int) -> Optional[dict[str, Any]]:
    v = await pool.fetchrow(
        """SELECT v.*, COALESCE(NULLIF(m.full_name,''), m.username, '') AS lead_name
           FROM cb_ventures v LEFT JOIN cb_members m ON m.community_id=v.community_id AND m.tg_user_id=v.lead_tg
           WHERE v.id=$1 AND v.community_id=$2""", int(venture_id), community_id)
    if not v:
        return None
    out = _out(v)
    out["stage_label"] = STAGES.get(v["stage"], v["stage"])
    out["roles"] = [_out(r) for r in await pool.fetch(
        """SELECT r.*, COALESCE(NULLIF(m.full_name,''), m.username, '') AS filled_name
           FROM cb_venture_roles r LEFT JOIN cb_members m
             ON m.community_id=$2 AND m.tg_user_id=r.filled_by_tg
           WHERE r.venture_id=$1 ORDER BY r.id""", v["id"], community_id)]
    apps = await pool.fetch(
        """SELECT a.*, r.title AS role_title, COALESCE(NULLIF(m.full_name,''), m.username, '') AS name
           FROM cb_venture_applications a JOIN cb_venture_roles r ON r.id=a.role_id
           LEFT JOIN cb_members m ON m.community_id=$2 AND m.tg_user_id=a.tg_user_id
           WHERE a.venture_id=$1 ORDER BY a.created_at DESC, a.id DESC LIMIT 100""", v["id"], community_id)
    out["applications"] = [{**_out(a), "status_label": APP_STATUSES.get(a["status"], a["status"])} for a in apps]
    ms = await pool.fetch("SELECT * FROM cb_venture_milestones WHERE venture_id=$1 ORDER BY done_at NULLS LAST, "
                          "due_date NULLS LAST, id", v["id"])
    out["milestones"] = [_out(m) for m in ms]
    out["events"] = [_out(e) for e in await pool.fetch(
        "SELECT * FROM cb_venture_events WHERE venture_id=$1 ORDER BY id DESC LIMIT 30", v["id"])]
    done = sum(1 for m in ms if m["done_at"])
    out["progress"] = {"done": done, "total": len(ms)}
    last = out["events"][0]["created_at"] if out["events"] else out["created_at"]
    out["last_activity"] = last
    return out


async def list_ventures(pool: asyncpg.Pool, community_id: int, *, stage: str = "", viewer: str = "owner",
                        limit: int = 50) -> dict[str, Any]:
    w, args = ["v.community_id=$1"], [community_id]
    if stage == "active":
        w.append("v.stage<>'closed'")
    elif stage in STAGES:
        args.append(stage)
        w.append(f"v.stage=${len(args)}")
    if viewer != "owner":
        w.append("v.visibility<>'admins'")
    where = " AND ".join(w)
    total = int(await pool.fetchval(f"SELECT COUNT(*) FROM cb_ventures v WHERE {where}", *args) or 0)
    args.append(max(1, min(int(limit), 200)))
    rows = await pool.fetch(
        f"""SELECT v.*, COALESCE(NULLIF(m.full_name,''), m.username, '') AS lead_name,
                   (SELECT COUNT(*) FROM cb_venture_roles r WHERE r.venture_id=v.id AND r.status='open') AS open_roles,
                   (SELECT string_agg(r.title, ', ' ORDER BY r.id) FROM cb_venture_roles r
                     WHERE r.venture_id=v.id AND r.status='open') AS open_role_titles,
                   (SELECT COUNT(*) FROM cb_venture_roles r WHERE r.venture_id=v.id AND r.status='filled') AS team,
                   (SELECT COUNT(*) FROM cb_venture_applications a WHERE a.venture_id=v.id AND a.status='pending')
                     AS pending_apps,
                   (SELECT COUNT(*) FILTER (WHERE done_at IS NOT NULL) FROM cb_venture_milestones x
                     WHERE x.venture_id=v.id) AS ms_done,
                   (SELECT COUNT(*) FROM cb_venture_milestones x WHERE x.venture_id=v.id) AS ms_total,
                   (SELECT MAX(created_at) FROM cb_venture_events e WHERE e.venture_id=v.id) AS last_event_at
            FROM cb_ventures v LEFT JOIN cb_members m ON m.community_id=v.community_id AND m.tg_user_id=v.lead_tg
            WHERE {where} ORDER BY (v.stage='closed'), v.updated_at DESC, v.id DESC LIMIT ${len(args)}""", *args)
    items = []
    for r in rows:
        d = _out(r)
        d["stage_label"] = STAGES.get(r["stage"], r["stage"])
        d["stale"] = bool(r["stage"] != "closed" and r["last_event_at"]
                          and (datetime.now(r["last_event_at"].tzinfo) - r["last_event_at"]).days >= STALE_DAYS)
        items.append(d)
    return {"items": items, "total": total}


async def suggest_candidates(pool: asyncpg.Pool, community_id: int, venture_id: int, *,
                             viewer: str = "owner", per_role: int = 5) -> list[dict[str, Any]]:
    """Кандидаты на открытые роли по графу: навыки и услуги участников, где
    есть общие основы слов с названием роли. Каждому — причина."""
    from services.community_opportunities import _overlap
    v = await pool.fetchrow("SELECT lead_tg FROM cb_ventures WHERE id=$1 AND community_id=$2",
                            int(venture_id), community_id)
    if not v:
        return []
    roles = await pool.fetch("SELECT id, title FROM cb_venture_roles WHERE venture_id=$1 AND status='open' "
                             "ORDER BY id", int(venture_id))
    team = {int(r["filled_by_tg"]) for r in await pool.fetch(
        "SELECT filled_by_tg FROM cb_venture_roles WHERE venture_id=$1 AND filled_by_tg IS NOT NULL",
        int(venture_id))}
    supply = await pool.fetch(
        """SELECT m.owner_tg_user_id AS tg, m.title AS member, n.title AS what, x.rel, n.provenance,
                  cm.open_to_intro, cm.visibility, cm.reputation
           FROM cb_edges x
           JOIN cb_entities m ON m.id=x.src_id AND m.kind='member' AND m.status='active'
           JOIN cb_entities n ON n.id=x.dst_id AND n.status='active'
           JOIN cb_members cm ON cm.id=m.member_id AND NOT cm.banned
           WHERE x.community_id=$1 AND x.rel IN ('has_skill','offers')""", community_id)
    out = []
    for role in roles:
        best: dict[int, dict[str, Any]] = {}
        for s in supply:
            tg = int(s["tg"])
            if tg == int(v["lead_tg"]) or tg in team:
                continue
            if viewer != "owner" and (not s["open_to_intro"] or s["visibility"] == "admins"):
                continue
            hit = _overlap(role["title"], s["what"])
            if not hit:
                continue
            score = len(hit) * (1.5 if s["provenance"] == "verified" else 1.0) + min(int(s["reputation"] or 0), 20) / 20
            cur = best.get(tg)
            if not cur or score > cur["score"]:
                best[tg] = {"role_id": role["id"], "role": role["title"], "tg_user_id": tg, "name": s["member"],
                            "score": round(score, 2), "open_to_intro": bool(s["open_to_intro"]),
                            "why": f"{'умеет' if s['rel'] == 'has_skill' else 'предлагает'} «{s['what']}»"
                                   + (" (подтверждено)" if s["provenance"] == "verified" else " (со слов участника)")}
        out += sorted(best.values(), key=lambda x: -x["score"])[:per_role]
    return out


def venture_text(v: dict[str, Any]) -> str:
    """Строка проекта для группы (без HTML — экранирует вызывающий)."""
    roles = v.get("open_role_titles") or ""
    prog = f" · вехи {v.get('ms_done', 0)}/{v.get('ms_total', 0)}" if v.get("ms_total") else ""
    return (f"№{v['id']} «{v['title']}» — {v['stage_label']}, автор {v.get('lead_name') or 'участник'}{prog}"
            + (f"\n   ищут: {roles}" if roles else ""))
