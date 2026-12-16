"""Trust Protocol — откуда известно то, что известно об участнике.

Три слоя, которые никогда не смешиваются в одно «доверие»:

* **заявлено** — что участник сам написал в профиле (`cb_members`);
* **подтверждено** — что администрация проверила, каким способом и кто
  (`cb_verifications`; отзыв подтверждения строку не стирает);
* **вычислено** — что следует из истории: завершённые заказы, оценки,
  проигранные споры, стаж, благодарности, совместные проекты.

Итоговая оценка — сумма слагаемых, каждое со своей строкой объяснения, без
скрытых весов: человек видит, за что ему начислено и за что снято.

Видимость: профиль с видимостью «администрация» другим участникам не
показывается; заявленные поля скрываются и при видимости «участники», если
смотрит посторонний (не участник сообщества).
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Optional

import asyncpg

FIELDS = {"identity": "Личность", "company": "Компания", "role": "Должность", "skill": "Навык",
          "other": "Другое"}
METHODS = {"document": "по документу", "call": "созвон", "reference": "рекомендация участника",
           "deal_history": "по истории сделок", "public_source": "публичный источник"}
DECLARED_FIELDS = ("specialization", "company", "about", "looking_for", "offers", "interests")


def _ts(v: Any) -> Any:
    return v.isoformat() if isinstance(v, datetime) else v


async def verify(pool: asyncpg.Pool, community_id: int, tg_user_id: int, *, field: str, value: str = "",
                 method: str, note: str = "", by: str = "владелец") -> dict[str, Any]:
    if field not in FIELDS:
        raise ValueError("Неизвестное поле подтверждения")
    if method not in METHODS:
        raise ValueError("Укажите способ проверки")
    m = await pool.fetchrow("SELECT id, company FROM cb_members WHERE community_id=$1 AND tg_user_id=$2",
                            community_id, int(tg_user_id))
    if not m:
        raise ValueError("Такого участника в сообществе нет")
    value = (value or "").strip()[:200]
    if field == "company" and not value:
        value = m["company"] or ""
    if field in ("company", "role", "skill") and not value:
        raise ValueError("Укажите, что именно подтверждено")
    r = await pool.fetchrow(
        """INSERT INTO cb_verifications(community_id, tg_user_id, field, value, method, note, verified_by)
           VALUES($1,$2,$3,$4,$5,$6,$7)
           ON CONFLICT (community_id, tg_user_id, field, lower(value)) WHERE revoked_at IS NULL
           DO UPDATE SET method=EXCLUDED.method, note=EXCLUDED.note, verified_by=EXCLUDED.verified_by
           RETURNING *""",
        community_id, int(tg_user_id), field, value, method, (note or "")[:500], by[:80])
    if field == "identity":
        # Старый флаг «✅» в каталоге — производное от подтверждения личности.
        await pool.execute("UPDATE cb_members SET verified=TRUE, verified_at=now(), verify_note=$3, "
                           "updated_at=now() WHERE community_id=$1 AND tg_user_id=$2",
                           community_id, int(tg_user_id), f"{METHODS[method]}; {note}"[:300])
    from services import community_society as soc
    await soc.mod_log(pool, community_id, by, "verify", int(tg_user_id),
                      f"{FIELDS[field]}{(': ' + value) if value else ''} — {METHODS[method]}")
    return {k: _ts(v) for k, v in dict(r).items()}


async def revoke(pool: asyncpg.Pool, community_id: int, verification_id: int, *, reason: str = "",
                 by: str = "владелец") -> Optional[dict[str, Any]]:
    r = await pool.fetchrow(
        "UPDATE cb_verifications SET revoked_at=now(), revoke_reason=$3 "
        "WHERE id=$1 AND community_id=$2 AND revoked_at IS NULL RETURNING *",
        int(verification_id), community_id, (reason or "")[:300])
    if not r:
        return None
    if r["field"] == "identity":
        still = await pool.fetchval(
            "SELECT 1 FROM cb_verifications WHERE community_id=$1 AND tg_user_id=$2 AND field='identity' "
            "AND revoked_at IS NULL", community_id, r["tg_user_id"])
        if not still:
            await pool.execute("UPDATE cb_members SET verified=FALSE, updated_at=now() "
                               "WHERE community_id=$1 AND tg_user_id=$2", community_id, r["tg_user_id"])
    from services import community_society as soc
    await soc.mod_log(pool, community_id, by, "verify_revoke", int(r["tg_user_id"]),
                      f"{FIELDS.get(r['field'], r['field'])}: {reason}"[:300])
    return {k: _ts(v) for k, v in dict(r).items()}


async def computed(pool: asyncpg.Pool, community_id: int, tg_user_id: int) -> dict[str, Any]:
    """Только то, что следует из записанной истории."""
    tg = int(tg_user_id)
    o = await pool.fetchrow(
        """SELECT COUNT(*) FILTER (WHERE status='completed' AND seller_tg=$2) AS done_seller,
                  COUNT(*) FILTER (WHERE status='completed' AND buyer_tg=$2) AS done_buyer,
                  COUNT(*) FILTER (WHERE status='cancelled' AND seller_tg=$2) AS cancelled_seller,
                  COUNT(*) FILTER (WHERE status='declined' AND seller_tg=$2) AS declined_seller,
                  COUNT(*) FILTER (WHERE status='disputed') AS disputes_open
           FROM cb_orders WHERE community_id=$1 AND (buyer_tg=$2 OR seller_tg=$2)""", community_id, tg)
    lost = int(await pool.fetchval(
        """SELECT COUNT(*) FROM cb_disputes d JOIN cb_orders o ON o.id=d.order_id
           WHERE d.community_id=$1 AND d.status='resolved'
             AND ((d.resolution='buyer' AND o.seller_tg=$2) OR (d.resolution='seller' AND o.buyer_tg=$2))""",
        community_id, tg) or 0)
    rv = await pool.fetchrow(
        "SELECT COUNT(*) AS n, AVG(stars)::float AS avg FROM cb_reviews "
        "WHERE community_id=$1 AND target_tg=$2 AND NOT hidden", community_id, tg)
    m = await pool.fetchrow("SELECT reputation, messages, joined_at, banned FROM cb_members "
                            "WHERE community_id=$1 AND tg_user_id=$2", community_id, tg)
    collab = int(await pool.fetchval(
        """SELECT COUNT(DISTINCT x.dst_id) FROM cb_edges x JOIN cb_entities e ON e.id=x.src_id
           WHERE x.community_id=$1 AND x.rel='collaborated' AND e.kind='member' AND e.owner_tg_user_id=$2""",
        community_id, tg) or 0)
    tenure = 0
    if m and m["joined_at"]:
        tenure = max(0, (datetime.now(timezone.utc) - m["joined_at"]).days)
    return {"deals_as_seller": int(o["done_seller"] or 0), "deals_as_buyer": int(o["done_buyer"] or 0),
            "cancelled_as_seller": int(o["cancelled_seller"] or 0),
            "declined_as_seller": int(o["declined_seller"] or 0),
            "disputes_open": int(o["disputes_open"] or 0), "disputes_lost": lost,
            "reviews": int(rv["n"] or 0), "avg_rating": round(rv["avg"], 2) if rv["avg"] is not None else None,
            "reputation": int(m["reputation"] or 0) if m else 0, "messages": int(m["messages"] or 0) if m else 0,
            "tenure_days": tenure, "collaborations": collab, "banned": bool(m and m["banned"])}


def score(verified: list[dict[str, Any]], comp: dict[str, Any]) -> tuple[int, list[str]]:
    """Прозрачная оценка 0–100: каждое слагаемое — своей строкой."""
    pts, why = 0, []

    def add(n: int, text: str) -> None:
        nonlocal pts
        if n:
            pts += n
            why.append(f"{'+' if n > 0 else '−'}{abs(n)} — {text}")

    fields = {v["field"] for v in verified}
    if "identity" in fields:
        add(20, "личность подтверждена администрацией")
    if "company" in fields:
        add(10, "компания подтверждена")
    extra = len([v for v in verified if v["field"] in ("role", "skill", "other")])
    add(min(extra, 3) * 4, f"подтверждённых навыков и ролей: {extra}")
    deals = comp["deals_as_seller"] + comp["deals_as_buyer"]
    add(min(deals, 10) * 3, f"завершённых сделок: {deals}")
    if comp["avg_rating"] is not None and comp["reviews"] >= 1:
        add(round((comp["avg_rating"] - 3) * 5), f"средняя оценка {comp['avg_rating']} по {comp['reviews']} отзывам")
    add(min(comp["collaborations"], 5) * 2, f"совместных проектов и сделок с разными людьми: {comp['collaborations']}")
    add(min(comp["reputation"], 20) // 2, f"благодарностей от участников: {comp['reputation']}")
    add(min(comp["tenure_days"] // 30, 6), f"в сообществе {comp['tenure_days']} дн.")
    add(-15 * comp["disputes_lost"], f"проигранных споров: {comp['disputes_lost']}")
    add(-3 * min(comp["cancelled_as_seller"], 5), f"отменённых заказов как исполнитель: {comp['cancelled_as_seller']}")
    if comp["banned"]:
        add(-100, "участник заблокирован")
    return max(0, min(100, pts)), why


async def profile(pool: asyncpg.Pool, community_id: int, tg_user_id: int, *,
                  viewer: str = "owner") -> Optional[dict[str, Any]]:
    """Профиль доверия. viewer: owner | member | outsider."""
    m = await pool.fetchrow("SELECT * FROM cb_members WHERE community_id=$1 AND tg_user_id=$2",
                            community_id, int(tg_user_id))
    if not m:
        return None
    vis = (m["visibility"] if "visibility" in m.keys() else "members") or "members"
    if viewer != "owner" and vis == "admins":
        return {"hidden": True, "name": m["full_name"] or m["username"] or "участник"}
    show_declared = viewer == "owner" or vis == "public" or (vis == "members" and viewer == "member")
    vrows = await pool.fetch(
        "SELECT * FROM cb_verifications WHERE community_id=$1 AND tg_user_id=$2 ORDER BY created_at DESC",
        community_id, int(tg_user_id))
    live = [{k: _ts(v) for k, v in dict(r).items()} for r in vrows if r["revoked_at"] is None]
    for v in live:
        v["field_label"] = FIELDS.get(v["field"], v["field"])
        v["method_label"] = METHODS.get(v["method"], v["method"])
    comp = await computed(pool, community_id, int(tg_user_id))
    pts, why = score(live, comp)
    declared: dict[str, Any] = {}
    if show_declared:
        for f in DECLARED_FIELDS:
            if f in m.keys() and m[f]:
                declared[f] = list(m[f]) if f == "interests" else m[f]
    reviews = await pool.fetch(
        """SELECT r.stars, r.body, r.created_at, COALESCE(NULLIF(a.full_name,''), a.username, '') AS author
           FROM cb_reviews r LEFT JOIN cb_members a ON a.community_id=r.community_id AND a.tg_user_id=r.author_tg
           WHERE r.community_id=$1 AND r.target_tg=$2 AND NOT r.hidden ORDER BY r.created_at DESC, r.id DESC LIMIT 10""",
        community_id, int(tg_user_id))
    out = {"tg_user_id": int(tg_user_id), "name": m["full_name"] or m["username"] or "участник",
           "username": m["username"], "visibility": vis, "declared": declared,
           "verified": live if viewer == "owner" else [
               {k: v[k] for k in ("field", "field_label", "value", "method_label", "created_at")} for v in live],
           "computed": comp, "score": pts, "explain": why,
           "reviews": [{k: _ts(v) for k, v in dict(r).items()} for r in reviews]}
    if viewer == "owner":
        out["revoked"] = [{k: _ts(v) for k, v in dict(r).items()} for r in vrows if r["revoked_at"] is not None]
    return out


def profile_text(p: dict[str, Any]) -> str:
    """Карточка доверия для группы (без HTML — экранирует вызывающий)."""
    if p.get("hidden"):
        return f"{p['name']}: профиль скрыт настройками видимости."
    c = p["computed"]
    lines = [f"🛡 {p['name']} — доверие {p['score']}/100"]
    if p["verified"]:
        lines.append("Подтверждено: " + "; ".join(
            f"{v['field_label']}{(' ' + v['value']) if v.get('value') else ''} ({v['method_label']})"
            for v in p["verified"]))
    else:
        lines.append("Подтверждено: ничего (всё ниже — со слов участника или из истории)")
    d = p.get("declared") or {}
    if d.get("specialization") or d.get("company"):
        lines.append("Заявлено: " + ", ".join(x for x in (d.get("specialization"), d.get("company")) if x))
    deals = c["deals_as_seller"] + c["deals_as_buyer"]
    hist = [f"сделок {deals}"]
    if c["avg_rating"] is not None:
        hist.append(f"оценка {c['avg_rating']} ({c['reviews']})")
    if c["disputes_lost"]:
        hist.append(f"проиграно споров {c['disputes_lost']}")
    hist.append(f"в сообществе {c['tenure_days']} дн.")
    lines.append("Из истории: " + ", ".join(hist))
    if p["explain"]:
        lines += ["", "Из чего оценка:"] + [f"  {w}" for w in p["explain"][:8]]
    return "\n".join(lines)[:3500]


async def list_verifications(pool: asyncpg.Pool, community_id: int, limit: int = 100) -> dict[str, Any]:
    total = int(await pool.fetchval("SELECT COUNT(*) FROM cb_verifications WHERE community_id=$1 "
                                    "AND revoked_at IS NULL", community_id) or 0)
    rows = await pool.fetch(
        """SELECT v.*, COALESCE(NULLIF(m.full_name,''), m.username, '') AS name
           FROM cb_verifications v LEFT JOIN cb_members m
             ON m.community_id=v.community_id AND m.tg_user_id=v.tg_user_id
           WHERE v.community_id=$1 AND v.revoked_at IS NULL ORDER BY v.created_at DESC, v.id DESC LIMIT $2""",
        community_id, max(1, min(int(limit), 300)))
    items = []
    for r in rows:
        d = {k: _ts(v) for k, v in dict(r).items()}
        d["field_label"] = FIELDS.get(d["field"], d["field"])
        d["method_label"] = METHODS.get(d["method"], d["method"])
        items.append(d)
    return {"items": items, "total": total}
