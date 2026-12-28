"""Community Intelligence Graph — семантическая модель сообщества.

Сущности (`cb_entities`) восьми видов — участник, компания, компетенция,
проект, цифровой актив, услуга, ресурс, потребность — и типизированные связи
между ними (`cb_edges`). Граф строится ТОЛЬКО из добровольно сообщённого:
профиль /me, заявки биржи, карточки, которые владелец или участник завёл сам.
Переписку граф не читает.

Три слоя достоверности держатся раздельно на каждой сущности и связи:
`declared` — заявил участник, `verified` — подтвердил владелец (с пометкой
чем), `computed` — выведено системой. Подтверждение не переживает правку:
изменённое заявление снова становится заявлением.

Видимость задаёт участник (`public` / `members` / `admins`): поиск от имени
участника группы не показывает того, что открыто только администрации.

Граф — фундамент Opportunity Engine (`services/community_opportunities`):
сопоставление «нужно ↔ умею/предлагаю» идёт по связям, а не по тексту.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

import asyncpg

KINDS = {
    "member": "Участник", "company": "Компания", "skill": "Компетенция", "project": "Проект",
    "asset": "Цифровой актив", "service": "Услуга", "resource": "Ресурс", "need": "Потребность",
}
KIND_EMOJI = {"member": "👤", "company": "🏢", "skill": "🧩", "project": "🚀", "asset": "📡",
              "service": "🛠", "resource": "📦", "need": "🔎"}
RELS = {
    "has_skill": "владеет компетенцией", "works_at": "работает в", "owns": "владеет",
    "offers": "предлагает", "needs": "ищет", "participates": "участвует в", "leads": "ведёт",
    "collaborated": "сотрудничал с", "interested_in": "интересуется", "related": "связано с",
}
PROVENANCE = {"declared": "заявлено участником", "verified": "подтверждено", "computed": "вычислено"}
VISIBILITY = {"public": "видно всем", "members": "видно участникам", "admins": "только администрации"}
# Какие связи от участника допустимы к сущности какого вида.
_REL_FOR_KIND = {"skill": "has_skill", "company": "works_at", "asset": "owns", "resource": "owns",
                 "service": "offers", "need": "needs", "project": "participates"}
STALE_DAYS = 180
MAX_TITLE = 160


def norm(title: str) -> str:
    """Ключ сравнения: регистр, ё, пунктуация и пробелы не различают сущности."""
    t = (title or "").lower().replace("ё", "е")
    t = re.sub(r"[^\w\s+#.-]", " ", t)
    return re.sub(r"\s+", " ", t).strip()[:MAX_TITLE]


def split_list(text: str, limit: int = 12) -> list[str]:
    """«трафик, боты; арбитраж» → ['трафик', 'боты', 'арбитраж']."""
    parts = re.split(r"[,;\n/|]+", text or "")
    out, seen = [], set()
    for p in parts:
        p = p.strip(" .•-—\t")
        n = norm(p)
        if len(n) >= 2 and n not in seen:
            seen.add(n)
            out.append(p[:MAX_TITLE])
    return out[:limit]


def _row(r: Any) -> dict[str, Any]:
    d = dict(r)
    if isinstance(d.get("attrs"), str):
        try:
            d["attrs"] = json.loads(d["attrs"])
        except ValueError:
            d["attrs"] = {}
    for k, v in list(d.items()):
        if isinstance(v, datetime):
            d[k] = v.isoformat()
    return d


def _viewer_vis(viewer: str) -> tuple[str, ...]:
    """Что видно смотрящему: владелец — всё, участник — public+members, гость — public."""
    return {"owner": ("public", "members", "admins"), "member": ("public", "members"),
            "public": ("public",)}.get(viewer, ("public",))


def entity_out(d: dict[str, Any]) -> dict[str, Any]:
    d = dict(d)
    d["kind_label"] = KINDS.get(d.get("kind"), d.get("kind"))
    d["emoji"] = KIND_EMOJI.get(d.get("kind"), "•")
    d["provenance_label"] = PROVENANCE.get(d.get("provenance"), d.get("provenance"))
    d["visibility_label"] = VISIBILITY.get(d.get("visibility"), d.get("visibility"))
    conf = d.get("confirmed_at")
    if conf:
        try:
            dt = datetime.fromisoformat(conf) if isinstance(conf, str) else conf
            d["stale"] = (datetime.now(timezone.utc) - dt) > timedelta(days=STALE_DAYS)
        except ValueError:
            d["stale"] = False
    return d


# ── Запись ───────────────────────────────────────────────────────────────────

async def upsert_entity(conn: Any, community_id: int, kind: str, title: str, *,
                        owner_tg_user_id: Optional[int] = None, description: str = "",
                        attrs: Optional[dict[str, Any]] = None, visibility: str = "members",
                        provenance: str = "declared", member_id: Optional[int] = None,
                        company_id: Optional[int] = None, listing_id: Optional[int] = None) -> int:
    """Сущность по (вид, нормализованное имя, владелец): повтор не плодит вторую.

    Изменённое описание снимает подтверждение: подтверждали другое."""
    if kind not in KINDS:
        raise ValueError("Неизвестный вид сущности")
    title = (title or "").strip()[:MAX_TITLE]
    n = norm(title)
    if not n:
        raise ValueError("Пустое название")
    if visibility not in VISIBILITY:
        visibility = "members"
    return int(await conn.fetchval(
        """INSERT INTO cb_entities(community_id, kind, title, norm, description, attrs, owner_tg_user_id,
                                   member_id, company_id, listing_id, visibility, provenance)
           VALUES($1,$2,$3,$4,$5,$6::jsonb,$7,$8,$9,$10,$11,$12)
           ON CONFLICT (community_id, kind, norm, COALESCE(owner_tg_user_id, 0)) DO UPDATE SET
             title=EXCLUDED.title,
             description=CASE WHEN EXCLUDED.description<>'' THEN EXCLUDED.description ELSE cb_entities.description END,
             attrs=CASE WHEN EXCLUDED.attrs<>'{}'::jsonb THEN EXCLUDED.attrs ELSE cb_entities.attrs END,
             member_id=COALESCE(EXCLUDED.member_id, cb_entities.member_id),
             company_id=COALESCE(EXCLUDED.company_id, cb_entities.company_id),
             listing_id=COALESCE(EXCLUDED.listing_id, cb_entities.listing_id),
             visibility=EXCLUDED.visibility,
             provenance=CASE
               WHEN cb_entities.provenance='verified'
                    AND (EXCLUDED.description='' OR EXCLUDED.description=cb_entities.description)
               THEN 'verified' ELSE EXCLUDED.provenance END,
             status='active', updated_at=now(), confirmed_at=now()
           RETURNING id""",
        community_id, kind, title, n, (description or "")[:2000],
        json.dumps(attrs or {}, ensure_ascii=False), owner_tg_user_id, member_id, company_id,
        listing_id, visibility, provenance))


async def link(conn: Any, community_id: int, src_id: int, dst_id: int, rel: str, *,
               provenance: str = "declared", note: str = "", weight: float = 1.0) -> None:
    if rel not in RELS or src_id == dst_id:
        return
    await conn.execute(
        """INSERT INTO cb_edges(community_id, src_id, dst_id, rel, provenance, note, weight)
           VALUES($1,$2,$3,$4,$5,$6,$7)
           ON CONFLICT (src_id, dst_id, rel) DO UPDATE SET
             provenance=CASE WHEN cb_edges.provenance='verified' THEN 'verified' ELSE EXCLUDED.provenance END,
             note=CASE WHEN EXCLUDED.note<>'' THEN EXCLUDED.note ELSE cb_edges.note END,
             weight=EXCLUDED.weight""",
        community_id, src_id, dst_id, rel, provenance, note[:300], float(weight))


def _member_title(m: dict[str, Any]) -> str:
    """Имя участника для графа. ЧИСТАЯ.

    Имя в Telegram может состоять из одних эмодзи или знаков («🔥🔥», «★»):
    у такого имени пустой ключ norm(), и upsert_entity отказывал «Пустое
    название». С 25.12.2026 это роняло graph_tick каждые 10 минут, и граф не
    догонял ни это сообщество, ни все следующие. Берём первое имя, у которого
    есть ключ, а в конце — «Участник <id>», у которого он есть всегда."""
    for cand in ((m.get("full_name") or "").strip(),
                 ("@" + m["username"]) if m.get("username") else ""):
        if norm(cand):
            return cand[:MAX_TITLE]
    return f"Участник {m.get('tg_user_id')}"[:MAX_TITLE]


def _keyed_title(*candidates: str, fallback: str) -> str:
    """Первое название с непустым ключом norm(), иначе запасное. ЧИСТАЯ.

    Заголовок заявки или название компании из одних эмодзи («🔥🔥🔥», «⭐️»)
    даёт пустой ключ, и upsert_entity отказывает «Пустое название». Такой
    отказ обрывал пересборку графа всего сообщества каждые 10 минут — как
    раньше имя участника (см. _member_title)."""
    for cand in candidates:
        cand = (cand or "").strip()
        if norm(cand):
            return cand[:MAX_TITLE]
    return fallback[:MAX_TITLE]


async def sync_member(pool: asyncpg.Pool, community_id: int, tg_user_id: int) -> Optional[int]:
    """Перенести профиль участника в граф. Идемпотентно.

    Связи участника, которых в профиле больше нет, снимаются (кроме
    подтверждённых владельцем и связей сотрудничества — их профиль не задаёт).
    Заявленные участником потребности и услуги, выпавшие из профиля,
    архивируются, а не удаляются: на них могут ссылаться знакомства."""
    m = await pool.fetchrow("SELECT * FROM cb_members WHERE community_id=$1 AND tg_user_id=$2",
                            community_id, tg_user_id)
    if not m:
        return None
    m = dict(m)
    vis = m.get("visibility") if m.get("visibility") in VISIBILITY else "members"
    async with pool.acquire() as conn:
        async with conn.transaction():
            if m["banned"]:
                await conn.execute(
                    "UPDATE cb_entities SET status='archived', updated_at=now() "
                    "WHERE community_id=$1 AND (member_id=$2 OR owner_tg_user_id=$3)",
                    community_id, m["id"], tg_user_id)
                return None
            me = await upsert_entity(
                conn, community_id, "member", _member_title(m), owner_tg_user_id=tg_user_id,
                description=(m.get("about") or "")[:2000], member_id=m["id"], visibility=vis,
                provenance="verified" if m["verified"] else "declared",
                attrs={"username": m.get("username") or "", "role": m.get("role"),
                       "reputation": m.get("reputation", 0), "open_to_intro": bool(m.get("open_to_intro"))})
            keep: set[tuple[int, str]] = set()
            owned_keep: set[int] = set()
            for s in split_list(m.get("specialization") or ""):
                sid = await upsert_entity(conn, community_id, "skill", s, provenance="computed",
                                          visibility="public")
                await link(conn, community_id, me, sid, "has_skill")
                keep.add((sid, "has_skill"))
            for i in (m.get("interests") or [])[:15]:
                if not norm(i):
                    continue  # интерес из одних эмодзи — узла не заводим, а не роняем сборку
                sid = await upsert_entity(conn, community_id, "skill", i, provenance="computed",
                                          visibility="public")
                await link(conn, community_id, me, sid, "interested_in")
                keep.add((sid, "interested_in"))
            if norm(m.get("company") or ""):
                cid = await conn.fetchval(
                    "SELECT id FROM cb_entities WHERE community_id=$1 AND kind='company' AND norm=$2 "
                    "ORDER BY owner_tg_user_id NULLS FIRST LIMIT 1", community_id, norm(m["company"]))
                if not cid:
                    cid = await upsert_entity(conn, community_id, "company", m["company"],
                                              owner_tg_user_id=tg_user_id, visibility=vis)
                await link(conn, community_id, me, cid, "works_at")
                keep.add((cid, "works_at"))
            for kind, field, rel in (("need", "looking_for", "needs"), ("service", "offers", "offers")):
                for t in split_list(m.get(field) or "", limit=8):
                    eid = await upsert_entity(conn, community_id, kind, t, owner_tg_user_id=tg_user_id,
                                              visibility=vis, member_id=None)
                    await link(conn, community_id, me, eid, rel)
                    keep.add((eid, rel))
                    owned_keep.add(eid)
            rows = await conn.fetch(
                "SELECT id, dst_id, rel, provenance FROM cb_edges WHERE src_id=$1 "
                "AND rel IN ('has_skill','interested_in','works_at','needs','offers')", me)
            drop = [r["id"] for r in rows
                    if (r["dst_id"], r["rel"]) not in keep and r["provenance"] != "verified"]
            if drop:
                await conn.execute("DELETE FROM cb_edges WHERE id = ANY($1::bigint[])", drop)
            # Профильные потребности и услуги, которых больше нет, — в архив.
            await conn.execute(
                """UPDATE cb_entities SET status='archived', updated_at=now()
                   WHERE community_id=$1 AND owner_tg_user_id=$2 AND kind IN ('need','service')
                     AND listing_id IS NULL AND provenance<>'verified' AND status='active'
                     AND NOT (id = ANY($3::bigint[]))""",
                community_id, tg_user_id, list(owned_keep))
            await conn.execute(
                "UPDATE cb_members SET profile_confirmed_at=now() WHERE id=$1", m["id"])
    return me


async def sync_company(pool: asyncpg.Pool, community_id: int, company_id: int) -> Optional[int]:
    c = await pool.fetchrow("SELECT * FROM cb_companies WHERE id=$1 AND community_id=$2",
                            company_id, community_id)
    if not c:
        return None
    async with pool.acquire() as conn:
        eid = await upsert_entity(
            conn, community_id, "company", _keyed_title(c["name"], fallback=f"Компания {c['id']}"),
            description=c["description"] or "",
            attrs={"category": c["category"] or "", "website": c["website"] or ""},
            company_id=c["id"], visibility="public",
            provenance="verified" if c["verified"] else "declared")
        if c["contact_user_id"]:
            mid = await conn.fetchval(
                "SELECT id FROM cb_entities WHERE community_id=$1 AND kind='member' AND owner_tg_user_id=$2",
                community_id, c["contact_user_id"])
            if mid:
                await link(conn, community_id, mid, eid, "works_at")
    return eid


_LISTING_KIND_TO_ENTITY = {"offer": ("service", "offers"), "service": ("service", "offers"),
                           "request": ("need", "needs"), "job": ("need", "needs"),
                           "project": ("project", "leads"), "partnership": ("need", "needs")}


async def sync_listing(pool: asyncpg.Pool, community_id: int, listing_id: int) -> Optional[int]:
    """Опубликованная заявка биржи → услуга / потребность / проект в графе."""
    l = await pool.fetchrow("SELECT * FROM cb_listings WHERE id=$1 AND community_id=$2",
                            listing_id, community_id)
    if not l or l["kind"] not in _LISTING_KIND_TO_ENTITY:
        return None
    kind, rel = _LISTING_KIND_TO_ENTITY[l["kind"]]
    active = l["status"] in ("approved", "published")
    async with pool.acquire() as conn:
        if not active:
            await conn.execute("UPDATE cb_entities SET status='archived', updated_at=now() "
                               "WHERE community_id=$1 AND listing_id=$2", community_id, listing_id)
            return None
        title = _keyed_title(l["title"], *(l["body"] or "").splitlines()[:3],
                             fallback=f"Публикация {l['id']}")
        eid = await upsert_entity(conn, community_id, kind, title, owner_tg_user_id=l["author_user_id"],
                                  description=(l["body"] or "")[:2000], listing_id=l["id"],
                                  attrs={"listing_kind": l["kind"]}, visibility="members")
        if l["author_user_id"]:
            mid = await conn.fetchval(
                "SELECT id FROM cb_entities WHERE community_id=$1 AND kind='member' AND owner_tg_user_id=$2",
                community_id, l["author_user_id"])
            if mid:
                await link(conn, community_id, mid, eid, rel)
    return eid


async def sync_community(pool: asyncpg.Pool, community_id: int) -> dict[str, int]:
    """Полная пересборка из профилей, компаний и заявок. Идемпотентна."""
    n = {"members": 0, "companies": 0, "listings": 0}
    for r in await pool.fetch("SELECT tg_user_id FROM cb_members WHERE community_id=$1", community_id):
        if await sync_member(pool, community_id, r["tg_user_id"]):
            n["members"] += 1
    for r in await pool.fetch("SELECT id FROM cb_companies WHERE community_id=$1", community_id):
        if await sync_company(pool, community_id, r["id"]):
            n["companies"] += 1
    for r in await pool.fetch("SELECT id FROM cb_listings WHERE community_id=$1", community_id):
        if await sync_listing(pool, community_id, r["id"]):
            n["listings"] += 1
    return n


async def add_entity(pool: asyncpg.Pool, community_id: int, *, kind: str, title: str,
                     owner_tg_user_id: Optional[int] = None, description: str = "",
                     attrs: Optional[dict[str, Any]] = None, visibility: str = "members") -> dict[str, Any]:
    """Карточка, заведённая вручную (актив, ресурс, проект, услуга…), с привязкой к участнику."""
    if kind == "member":
        raise ValueError("Участник появляется в графе сам — из профиля /me")
    async with pool.acquire() as conn:
        eid = await upsert_entity(conn, community_id, kind, title, owner_tg_user_id=owner_tg_user_id,
                                  description=description, attrs=attrs, visibility=visibility)
        if owner_tg_user_id:
            mid = await conn.fetchval(
                "SELECT id FROM cb_entities WHERE community_id=$1 AND kind='member' AND owner_tg_user_id=$2",
                community_id, owner_tg_user_id)
            rel = _REL_FOR_KIND.get(kind, "related")
            if kind == "project":
                rel = "leads"
            if mid:
                await link(conn, community_id, mid, eid, rel)
        # Проекту можно перечислить нужные роли — они станут потребностями проекта.
        if kind == "project" and attrs and isinstance(attrs.get("roles"), list):
            for role in attrs["roles"][:12]:
                sid = await upsert_entity(conn, community_id, "skill", str(role), provenance="computed",
                                          visibility="public")
                await link(conn, community_id, eid, sid, "needs", provenance="declared")
    return await get_entity(pool, community_id, eid, viewer="owner") or {}


async def verify_entity(pool: asyncpg.Pool, community_id: int, entity_id: int, *,
                        verified: bool, note: str = "") -> bool:
    r = await pool.execute(
        """UPDATE cb_entities SET provenance=CASE WHEN $3 THEN 'verified' ELSE 'declared' END,
                  verified_at=CASE WHEN $3 THEN now() ELSE NULL END, verify_note=$4, updated_at=now()
           WHERE id=$1 AND community_id=$2""", entity_id, community_id, bool(verified), (note or "")[:300])
    return r.endswith(" 1")


async def archive_entity(pool: asyncpg.Pool, community_id: int, entity_id: int) -> bool:
    r = await pool.execute("UPDATE cb_entities SET status='archived', updated_at=now() "
                           "WHERE id=$1 AND community_id=$2 AND kind<>'member'", entity_id, community_id)
    return r.endswith(" 1")


async def confirm_entity(pool: asyncpg.Pool, community_id: int, entity_id: int) -> bool:
    """«Данные актуальны» — сбрасывает признак устаревания."""
    r = await pool.execute("UPDATE cb_entities SET confirmed_at=now() WHERE id=$1 AND community_id=$2",
                           entity_id, community_id)
    return r.endswith(" 1")


# ── Чтение ───────────────────────────────────────────────────────────────────

async def search(pool: asyncpg.Pool, community_id: int, *, q: str = "", kinds: Optional[list[str]] = None,
                 viewer: str = "owner", provenance: str = "", stale_only: bool = False,
                 limit: int = 60, offset: int = 0) -> dict[str, Any]:
    where = ["e.community_id=$1", "e.status='active'", "e.visibility = ANY($2::text[])"]
    args: list[Any] = [community_id, list(_viewer_vis(viewer))]
    if kinds:
        args.append([k for k in kinds if k in KINDS] or ["-"])
        where.append(f"e.kind = ANY(${len(args)}::text[])")
    if q.strip():
        args.append(f"%{norm(q)[:80]}%")
        where.append(f"(e.norm LIKE ${len(args)} OR lower(e.description) LIKE ${len(args)})")
    if provenance in PROVENANCE:
        args.append(provenance)
        where.append(f"e.provenance=${len(args)}")
    if stale_only:
        where.append(f"e.confirmed_at < now() - interval '{STALE_DAYS} days'")
    w = " AND ".join(where)
    total = int(await pool.fetchval(f"SELECT COUNT(*) FROM cb_entities e WHERE {w}", *args) or 0)
    args += [max(1, min(int(limit), 200)), max(0, int(offset))]
    rows = await pool.fetch(
        f"""SELECT e.*, (SELECT COUNT(*) FROM cb_edges x WHERE x.src_id=e.id OR x.dst_id=e.id) AS degree
            FROM cb_entities e WHERE {w}
            ORDER BY degree DESC, e.updated_at DESC, e.id
            LIMIT ${len(args) - 1} OFFSET ${len(args)}""", *args)
    return {"items": [entity_out(_row(r)) for r in rows], "total": total}


async def get_entity(pool: asyncpg.Pool, community_id: int, entity_id: int, *,
                     viewer: str = "owner") -> Optional[dict[str, Any]]:
    """Сущность и её соседи, сгруппированные по связи, — с учётом видимости."""
    vis = list(_viewer_vis(viewer))
    e = await pool.fetchrow("SELECT * FROM cb_entities WHERE id=$1 AND community_id=$2 "
                            "AND visibility = ANY($3::text[])", entity_id, community_id, vis)
    if not e:
        return None
    rows = await pool.fetch(
        """SELECT x.rel, x.provenance AS edge_provenance, x.note, x.src_id = $1 AS outgoing, n.*
           FROM cb_edges x JOIN cb_entities n ON n.id = CASE WHEN x.src_id=$1 THEN x.dst_id ELSE x.src_id END
           WHERE (x.src_id=$1 OR x.dst_id=$1) AND x.community_id=$2 AND n.status='active'
             AND n.visibility = ANY($3::text[])
           ORDER BY x.rel, n.title""", entity_id, community_id, vis)
    out = entity_out(_row(e))
    links = []
    for r in rows:
        d = entity_out(_row(r))
        d["rel_label"] = RELS.get(r["rel"], r["rel"]) if r["outgoing"] else "← " + RELS.get(r["rel"], r["rel"])
        d["edge_provenance_label"] = PROVENANCE.get(r["edge_provenance"], "")
        links.append(d)
    out["links"] = links
    return out


async def subgraph(pool: asyncpg.Pool, community_id: int, *, center_id: Optional[int] = None,
                   kinds: Optional[list[str]] = None, viewer: str = "owner",
                   limit: int = 120) -> dict[str, Any]:
    """Узлы и рёбра для рисунка. С центром — его окрестность в два шага,
    без центра — самые связанные узлы сообщества."""
    vis = list(_viewer_vis(viewer))
    limit = max(10, min(int(limit), 300))
    kind_list = [k for k in (kinds or []) if k in KINDS] or list(KINDS)
    if center_id:
        ids = {int(center_id)}
        frontier = {int(center_id)}
        for _ in range(2):
            if not frontier or len(ids) >= limit:
                break
            rows = await pool.fetch(
                """SELECT CASE WHEN src_id = ANY($1::bigint[]) THEN dst_id ELSE src_id END AS n
                   FROM cb_edges WHERE community_id=$2 AND (src_id = ANY($1::bigint[]) OR dst_id = ANY($1::bigint[]))
                   LIMIT $3""", list(frontier), community_id, limit * 3)
            frontier = {r["n"] for r in rows} - ids
            ids |= set(list(frontier)[: max(0, limit - len(ids))])
        nodes = await pool.fetch(
            """SELECT * FROM cb_entities WHERE community_id=$1 AND id = ANY($2::bigint[]) AND status='active'
               AND visibility = ANY($3::text[]) AND (kind = ANY($4::text[]) OR id=$5)""",
            community_id, list(ids), vis, kind_list, int(center_id))
    else:
        nodes = await pool.fetch(
            """SELECT e.* FROM cb_entities e
               WHERE e.community_id=$1 AND e.status='active' AND e.visibility = ANY($2::text[])
                 AND e.kind = ANY($3::text[])
               ORDER BY (SELECT COUNT(*) FROM cb_edges x WHERE x.src_id=e.id OR x.dst_id=e.id) DESC, e.id
               LIMIT $4""", community_id, vis, kind_list, limit)
    node_ids = [r["id"] for r in nodes]
    edges = await pool.fetch(
        """SELECT src_id, dst_id, rel, provenance FROM cb_edges
           WHERE community_id=$1 AND src_id = ANY($2::bigint[]) AND dst_id = ANY($2::bigint[])""",
        community_id, node_ids)
    return {"nodes": [{"id": r["id"], "kind": r["kind"], "title": r["title"],
                       "emoji": KIND_EMOJI.get(r["kind"], "•"), "provenance": r["provenance"]} for r in nodes],
            "edges": [{"src_id": e["src_id"], "dst_id": e["dst_id"], "rel": e["rel"],
                       "rel_label": RELS.get(e["rel"], e["rel"]), "provenance": e["provenance"]} for e in edges]}


async def stats(pool: asyncpg.Pool, community_id: int) -> dict[str, Any]:
    by_kind = {r["kind"]: r["n"] for r in await pool.fetch(
        "SELECT kind, COUNT(*) AS n FROM cb_entities WHERE community_id=$1 AND status='active' GROUP BY kind",
        community_id)}
    by_prov = {r["provenance"]: r["n"] for r in await pool.fetch(
        "SELECT provenance, COUNT(*) AS n FROM cb_entities WHERE community_id=$1 AND status='active' "
        "GROUP BY provenance", community_id)}
    edges = int(await pool.fetchval("SELECT COUNT(*) FROM cb_edges WHERE community_id=$1", community_id) or 0)
    stale = int(await pool.fetchval(
        f"SELECT COUNT(*) FROM cb_entities WHERE community_id=$1 AND status='active' "
        f"AND confirmed_at < now() - interval '{STALE_DAYS} days'", community_id) or 0)
    top_skills = [dict(r) for r in await pool.fetch(
        """SELECT e.id, e.title, COUNT(x.id) AS members FROM cb_entities e
           JOIN cb_edges x ON x.dst_id=e.id AND x.rel='has_skill'
           WHERE e.community_id=$1 AND e.kind='skill' AND e.status='active'
           GROUP BY e.id, e.title ORDER BY members DESC, e.title LIMIT 12""", community_id)]
    top_needs = [dict(r) for r in await pool.fetch(
        """SELECT e.id, e.title, e.owner_tg_user_id FROM cb_entities e
           WHERE e.community_id=$1 AND e.kind='need' AND e.status='active'
           ORDER BY e.updated_at DESC, e.id LIMIT 12""", community_id)]
    return {"by_kind": {k: by_kind.get(k, 0) for k in KINDS}, "by_provenance": by_prov,
            "edges": edges, "stale": stale, "top_skills": top_skills, "recent_needs": top_needs,
            "kinds": KINDS, "rels": RELS}
