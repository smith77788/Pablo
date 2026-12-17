"""Opportunity Engine — деловые возможности поверх Community Intelligence Graph.

Источник — граф (`services/community_graph`), а не текст переписки:
потребность участника (`needs`) сопоставляется с компетенциями (`has_skill`),
услугами (`offers`), активами и ресурсами (`owns`) других участников. Каждая
рекомендация несёт объяснение — какие именно узлы совпали и насколько им можно
верить (заявлено / подтверждено), — потому что «вам подходит Иван» без
причины ничего не стоит.

Контакт — только по согласию. Участник, не включивший «открыт к
знакомствам», в выдаче для других участников не показывается вовсе;
владелец видит всех, но знакомство всё равно уходит адресату запросом,
который тот принимает или отклоняет (`cb_intros`). Результат сотрудничества
(сделка, проект, найм, без результата) записывается в ту же строку и
превращается в связь `collaborated` — так растёт история доверия.
"""
from __future__ import annotations

import math
import re
from datetime import datetime
from typing import Any, Optional

import asyncpg

from services import community_graph as cg

INTRO_STATUSES = {"pending": "Ждёт ответа", "accepted": "Принято", "declined": "Отклонено",
                  "expired": "Истекло", "undeliverable": "Не доставлено"}
OUTCOMES = {"deal": "Сделка", "project": "Совместный проект", "hire": "Найм", "no_result": "Без результата"}
INTRO_TTL_DAYS = 14
MAX_OPEN_INTROS_PER_DAY = 5


def _stems(text: str) -> set[str]:
    """Грубые основы слов: «трафика», «трафик» → «трафик». Короткие слова — целиком."""
    out = set()
    for w in re.findall(r"[a-zа-яё0-9+#]{3,}", (text or "").lower().replace("ё", "е")):
        out.add(w[:6] if len(w) > 6 else w)
    return out


def _overlap(a: str, b: str) -> set[str]:
    return _stems(a) & _stems(b)


async def _supply(pool: asyncpg.Pool, community_id: int) -> list[dict[str, Any]]:
    """Что участники умеют и предлагают: (участник, узел, связь, достоверность)."""
    rows = await pool.fetch(
        """SELECT m.owner_tg_user_id AS tg, m.title AS member, m.provenance AS member_prov,
                  m.attrs AS member_attrs, m.visibility AS member_vis,
                  n.id AS node_id, n.kind, n.title, n.description, n.provenance,
                  x.rel, x.provenance AS edge_prov,
                  cm.reputation, cm.verified, cm.open_to_intro, cm.messages
           FROM cb_edges x
           JOIN cb_entities m ON m.id=x.src_id AND m.kind='member' AND m.status='active'
           JOIN cb_entities n ON n.id=x.dst_id AND n.status='active'
           JOIN cb_members cm ON cm.id=m.member_id AND NOT cm.banned
           WHERE x.community_id=$1 AND x.rel IN ('has_skill','offers','owns','works_at')""", community_id)
    return [dict(r) for r in rows]


async def _needs(pool: asyncpg.Pool, community_id: int, need_id: Optional[int] = None) -> list[dict[str, Any]]:
    args: list[Any] = [community_id]
    extra = ""
    if need_id:
        args.append(need_id)
        extra = " AND n.id=$2"
    rows = await pool.fetch(
        f"""SELECT n.id, n.title, n.description, n.owner_tg_user_id AS tg, n.listing_id, n.provenance,
                   COALESCE(m.title, '') AS seeker
            FROM cb_entities n
            LEFT JOIN cb_entities m ON m.community_id=n.community_id AND m.kind='member'
                 AND m.owner_tg_user_id=n.owner_tg_user_id
            WHERE n.community_id=$1 AND n.kind='need' AND n.status='active'{extra}
            ORDER BY n.updated_at DESC, n.id LIMIT 300""", *args)
    return [dict(r) for r in rows]


def _score(hit: set[str], s: dict[str, Any]) -> float:
    sc = 3.0 * len(hit)
    if s["provenance"] == "verified" or s["edge_prov"] == "verified":
        sc += 2.0
    if s["verified"]:
        sc += 1.5
    sc += min(3.0, math.log1p(max(0, int(s["reputation"] or 0))))
    sc += min(1.0, math.log1p(max(0, int(s["messages"] or 0))) / 5)
    if s["rel"] == "offers":
        sc += 1.0
    return round(sc, 2)


def _why(need: dict[str, Any], s: dict[str, Any], hit: set[str]) -> str:
    rel = {"has_skill": "компетенция", "offers": "предлагает", "owns": "владеет",
           "works_at": "компания"}.get(s["rel"], s["rel"])
    trust = "подтверждено" if (s["provenance"] == "verified" or s["edge_prov"] == "verified") else "заявлено"
    tail = []
    if s["verified"]:
        tail.append("профиль подтверждён")
    if int(s["reputation"] or 0) > 0:
        tail.append(f"репутация {s['reputation']}")
    return (f"нужно «{need['title']}» ↔ {rel} «{s['title']}» ({trust}); совпало: {', '.join(sorted(hit))}"
            + ("; " + ", ".join(tail) if tail else ""))


async def match_needs(pool: asyncpg.Pool, community_id: int, *, viewer: str = "owner",
                      need_id: Optional[int] = None, limit: int = 60) -> list[dict[str, Any]]:
    """Потребность → кандидаты с причинами. Участник — только открытые к знакомствам."""
    supply = await _supply(pool, community_id)
    out: list[dict[str, Any]] = []
    for need in await _needs(pool, community_id, need_id):
        text = need["title"] + " " + (need["description"] or "")
        best: dict[int, dict[str, Any]] = {}
        for s in supply:
            if s["tg"] == need["tg"]:
                continue
            if viewer != "owner" and not s["open_to_intro"]:
                continue
            if viewer != "owner" and s["member_vis"] == "admins":
                continue
            hit = _overlap(text, s["title"] + " " + (s["description"] or ""))
            if not hit:
                continue
            sc = _score(hit, s)
            cur = best.get(s["tg"])
            if cur and cur["score"] >= sc:
                continue
            best[s["tg"]] = {"need_id": need["id"], "need": need["title"], "seeker_id": need["tg"],
                             "seeker": need["seeker"], "candidate_id": s["tg"], "candidate": s["member"],
                             "via": s["title"], "via_kind": cg.KINDS.get(s["kind"], s["kind"]),
                             "open_to_intro": bool(s["open_to_intro"]), "score": sc,
                             "why": _why(need, s, hit)}
        out.extend(sorted(best.values(), key=lambda x: -x["score"])[:5])
    out.sort(key=lambda x: -x["score"])
    return out[: max(1, min(int(limit), 300))]


async def mutual_pairs(pool: asyncpg.Pool, community_id: int, *, limit: int = 40) -> list[dict[str, Any]]:
    """Взаимодополняющие пары: A нужно то, что умеет B, И B нужно то, что умеет A."""
    supply = await _supply(pool, community_id)
    needs = await _needs(pool, community_id)
    by_member_supply: dict[int, list[dict[str, Any]]] = {}
    for s in supply:
        by_member_supply.setdefault(s["tg"], []).append(s)
    by_member_needs: dict[int, list[dict[str, Any]]] = {}
    for n in needs:
        if n["tg"]:
            by_member_needs.setdefault(n["tg"], []).append(n)

    def covers(seeker: int, giver: int) -> Optional[tuple[str, str, set[str]]]:
        for n in by_member_needs.get(seeker, []):
            for s in by_member_supply.get(giver, []):
                hit = _overlap(n["title"] + " " + (n["description"] or ""), s["title"])
                if hit:
                    return n["title"], s["title"], hit
        return None

    out = []
    members = sorted(set(by_member_needs) & set(by_member_supply))
    names = {s["tg"]: s["member"] for s in supply}
    for i, a in enumerate(members):
        for b in members[i + 1:]:
            ab, ba = covers(a, b), covers(b, a)
            if ab and ba:
                out.append({"a_id": a, "a": names.get(a, str(a)), "b_id": b, "b": names.get(b, str(b)),
                            "why": f"{names.get(a, a)} ищет «{ab[0]}» — у {names.get(b, b)} есть «{ab[1]}»; "
                                   f"{names.get(b, b)} ищет «{ba[0]}» — у {names.get(a, a)} есть «{ba[1]}»",
                            "score": len(ab[2]) + len(ba[2])})
    out.sort(key=lambda x: -x["score"])
    return out[:limit]


async def assemble_team(pool: asyncpg.Pool, community_id: int, project_id: int, *,
                        viewer: str = "owner") -> dict[str, Any]:
    """Команда под проект: роли проекта (связи needs → компетенция) покрываются
    участниками жадно — сильнейший кандидат на каждую роль, без повторов, если
    есть альтернатива. Непокрытые роли называются прямо."""
    p = await pool.fetchrow("SELECT * FROM cb_entities WHERE id=$1 AND community_id=$2 AND kind='project'",
                            project_id, community_id)
    if not p:
        raise ValueError("Проект не найден")
    roles = [dict(r) for r in await pool.fetch(
        """SELECT n.id, n.title FROM cb_edges x JOIN cb_entities n ON n.id=x.dst_id
           WHERE x.src_id=$1 AND x.rel='needs' ORDER BY n.title""", project_id)]
    supply = await _supply(pool, community_id)
    used: set[int] = set()
    team, missing = [], []
    for role in roles:
        cands = []
        for s in supply:
            if s["tg"] == p["owner_tg_user_id"]:
                continue
            if viewer != "owner" and not s["open_to_intro"]:
                continue
            hit = _overlap(role["title"], s["title"] + " " + (s["description"] or ""))
            if hit:
                cands.append((_score(hit, s) - (5 if s["tg"] in used else 0), s, hit))
        if not cands:
            missing.append(role["title"])
            continue
        cands.sort(key=lambda c: -c[0])
        sc, s, hit = cands[0]
        used.add(s["tg"])
        team.append({"role": role["title"], "member_id": s["tg"], "member": s["member"], "via": s["title"],
                     "score": round(sc, 2), "alternatives": [c[1]["member"] for c in cands[1:4]],
                     "why": f"роль «{role['title']}» ↔ «{s['title']}»; совпало: {', '.join(sorted(hit))}"})
    return {"project": {"id": p["id"], "title": p["title"]}, "roles": len(roles), "team": team,
            "missing": missing}


# ── Знакомства по согласию ───────────────────────────────────────────────────

async def create_intro(pool: asyncpg.Pool, community_id: int, *, from_tg: int, to_tg: int,
                       reason: str, origin: str = "member", entity_id: Optional[int] = None) -> dict[str, Any]:
    """Запрос знакомства. Ничего не отправляет: доставку делает операция
    community_intro, а адресат решает сам. Один открытый запрос на пару."""
    if from_tg == to_tg:
        raise ValueError("Нельзя познакомить участника с самим собой")
    reason = (reason or "").strip()
    if len(reason) < 10:
        raise ValueError("Напишите причину знакомства — хотя бы одно предложение")
    to = await pool.fetchrow("SELECT open_to_intro, banned FROM cb_members WHERE community_id=$1 AND tg_user_id=$2",
                             community_id, to_tg)
    if not to or to["banned"]:
        raise ValueError("Адресат не состоит в сообществе")
    if origin == "member" and not to["open_to_intro"]:
        raise ValueError("Участник не открыт к знакомствам")
    if origin == "member":
        today = int(await pool.fetchval(
            "SELECT COUNT(*) FROM cb_intros WHERE community_id=$1 AND from_tg=$2 AND created_at > now() - interval '1 day'",
            community_id, from_tg) or 0)
        if today >= MAX_OPEN_INTROS_PER_DAY:
            raise ValueError(f"Не больше {MAX_OPEN_INTROS_PER_DAY} запросов знакомства в сутки")
    r = await pool.fetchrow(
        """INSERT INTO cb_intros(community_id, from_tg, to_tg, entity_id, reason, origin)
           VALUES($1,$2,$3,$4,$5,$6)
           ON CONFLICT (community_id, from_tg, to_tg) WHERE status='pending' DO NOTHING
           RETURNING *""", community_id, from_tg, to_tg, entity_id, reason[:600],
        origin if origin in ("member", "owner", "engine") else "member")
    if not r:
        raise ValueError("Такой запрос уже ждёт ответа")
    return intro_out(r)


def intro_out(r: Any) -> dict[str, Any]:
    d = dict(r)
    for k, v in list(d.items()):
        if isinstance(v, datetime):
            d[k] = v.isoformat()
    d["status_label"] = INTRO_STATUSES.get(d.get("status"), d.get("status"))
    d["outcome_label"] = OUTCOMES.get(d.get("outcome") or "", "")
    return d


async def decide_intro(pool: asyncpg.Pool, community_id: int, intro_id: int, *, by_tg: int,
                       accept: bool) -> Optional[dict[str, Any]]:
    """Решает только адресат, и только пока запрос открыт."""
    r = await pool.fetchrow(
        """UPDATE cb_intros SET status=$4, decided_at=now()
           WHERE id=$1 AND community_id=$2 AND to_tg=$3 AND status='pending'
             AND created_at > now() - make_interval(days => $5)
           RETURNING *""", intro_id, community_id, by_tg, "accepted" if accept else "declined", INTRO_TTL_DAYS)
    return intro_out(r) if r else None


async def mark_undeliverable(pool: asyncpg.Pool, intro_id: int) -> None:
    await pool.execute("UPDATE cb_intros SET status='undeliverable', decided_at=now() "
                       "WHERE id=$1 AND status='pending'", intro_id)


async def expire_intros(pool: asyncpg.Pool) -> int:
    r = await pool.execute(
        "UPDATE cb_intros SET status='expired', decided_at=now() WHERE status='pending' "
        "AND created_at < now() - make_interval(days => $1)", INTRO_TTL_DAYS)
    try:
        return int(r.split()[-1])
    except (ValueError, IndexError):
        return 0


async def record_outcome(pool: asyncpg.Pool, community_id: int, intro_id: int, *, outcome: str,
                         note: str = "") -> Optional[dict[str, Any]]:
    """Итог сотрудничества по принятому знакомству. Сделка/проект/найм ставят
    обоим участникам связь «сотрудничал» в графе (вычисленную, не заявленную)."""
    if outcome not in OUTCOMES:
        raise ValueError("Неизвестный итог")
    r = await pool.fetchrow(
        """UPDATE cb_intros SET outcome=$3, outcome_note=$4, outcome_at=now()
           WHERE id=$1 AND community_id=$2 AND status='accepted' RETURNING *""",
        intro_id, community_id, outcome, (note or "")[:500])
    if not r:
        return None
    if outcome != "no_result":
        a = await pool.fetchval("SELECT id FROM cb_entities WHERE community_id=$1 AND kind='member' "
                                "AND owner_tg_user_id=$2", community_id, r["from_tg"])
        b = await pool.fetchval("SELECT id FROM cb_entities WHERE community_id=$1 AND kind='member' "
                                "AND owner_tg_user_id=$2", community_id, r["to_tg"])
        if a and b:
            async with pool.acquire() as conn:
                await cg.link(conn, community_id, a, b, "collaborated", provenance="computed",
                              note=OUTCOMES[outcome])
                await cg.link(conn, community_id, b, a, "collaborated", provenance="computed",
                              note=OUTCOMES[outcome])
    return intro_out(r)


async def list_intros(pool: asyncpg.Pool, community_id: int, *, status: str = "",
                      limit: int = 100) -> list[dict[str, Any]]:
    args: list[Any] = [community_id]
    extra = ""
    if status in INTRO_STATUSES:
        args.append(status)
        extra = " AND i.status=$2"
    args.append(max(1, min(int(limit), 300)))
    rows = await pool.fetch(
        f"""SELECT i.*, COALESCE(a.full_name, a.username, '') AS from_name,
                   COALESCE(b.full_name, b.username, '') AS to_name
            FROM cb_intros i
            LEFT JOIN cb_members a ON a.community_id=i.community_id AND a.tg_user_id=i.from_tg
            LEFT JOIN cb_members b ON b.community_id=i.community_id AND b.tg_user_id=i.to_tg
            WHERE i.community_id=$1{extra} ORDER BY i.created_at DESC, i.id DESC LIMIT ${len(args)}""", *args)
    return [intro_out(r) for r in rows]


async def outcome_stats(pool: asyncpg.Pool, community_id: int) -> dict[str, Any]:
    r = await pool.fetchrow(
        """SELECT COUNT(*) AS total,
                  COUNT(*) FILTER (WHERE status='accepted') AS accepted,
                  COUNT(*) FILTER (WHERE status='declined') AS declined,
                  COUNT(*) FILTER (WHERE status='pending') AS pending,
                  COUNT(*) FILTER (WHERE outcome IN ('deal','project','hire')) AS success,
                  COUNT(*) FILTER (WHERE outcome='no_result') AS no_result
           FROM cb_intros WHERE community_id=$1""", community_id)
    d = dict(r) if r else {}
    decided = (d.get("accepted") or 0) + (d.get("declined") or 0)
    d["accept_rate"] = round(100 * (d.get("accepted") or 0) / decided) if decided else None
    d["success_rate"] = round(100 * (d.get("success") or 0) / d["accepted"]) if d.get("accepted") else None
    return d


def intro_request_text(community_title: str, from_name: str, reason: str) -> str:
    return (f"🤝 Запрос знакомства в сообществе «{community_title}»\n\n"
            f"От: {from_name}\nПричина: {reason}\n\n"
            "Если примете — бот пришлёт вам обоим контакты друг друга. "
            "Если откажетесь — отправитель увидит только «отклонено», без подробностей.")
