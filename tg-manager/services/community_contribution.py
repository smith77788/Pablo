"""Оценка вклада участника: чем он помог сообществу, а не сколько написал.

Два независимых счёта:

* **ядро** — отдаёт опыт и помогает: благодарности от разных людей, материалы
  базы знаний, принятые заказы с хорошей оценкой, ровное участие по неделям;
* **связной** — соединяет людей: знакомства, на которые согласились обе
  стороны, и подтверждённый ими результат.

Число сообщений не даёт ни одного очка: его дешевле всего накрутить.

Защита от накруток встроена в сам счёт, а не стоит рядом:
  • благодарность новичка (младше `TRUST_DAYS` дней или почти не писавшего)
    ничего не весит — фабрика свежих аккаунтов бесполезна;
  • взаимные благодарности весят вчетверо меньше, а если они составляют
    большинство, участник помечается и сам статус не получает;
  • повтор от одного человека почти не прибавляет: важно, скольким помог;
  • вклад стареет: половина веса уходит за `HALF_LIFE` дней.

Каждое очко объясняется строкой — её видят и владелец, и сам участник.
Функции `core_score` и `node_score` чистые; базу читает только `collect`.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import asyncpg

WINDOW_DAYS = 90
HALF_LIFE = 45.0
TRUST_DAYS = 7
TRUST_MESSAGES = 5
MIN_PEOPLE = 3          # скольким разным людям нужно помочь
MIN_WEEKS = 4           # в скольких неделях из восьми участник писал
KB_INSTEAD_OF_PEOPLE = 3
PER_PERSON_CONNECTS = 3


def decay(at: datetime, now: datetime) -> float:
    return 0.5 ** (max(0.0, (now - at).total_seconds() / 86400) / HALF_LIFE)


def _n(value: float) -> int:
    return int(round(value))


def empty_signals() -> dict[str, Any]:
    return {"thanks": [], "kb": [], "deals": [], "weeks": 0, "connects": [], "wins": []}


def core_score(s: dict[str, Any], now: datetime) -> dict[str, Any]:
    """thanks: {from, n, at, trusted, mutual}; kb: [дата]; deals: {buyer, at}."""
    why: list[str] = []
    trusted = [t for t in s["thanks"] if t["trusted"]]
    honest = [t for t in trusted if not t["mutual"]]
    pts = 0.0
    thanks = sum(4 * min(1.5, 1 + 0.25 * (t["n"] - 1)) * (0.25 if t["mutual"] else 1) * decay(t["at"], now)
                 for t in trusted)
    if trusted:
        pts += thanks
        why.append(f"+{_n(thanks)} — благодарности от разных участников: {len(trusted)}")
    ignored = len(s["thanks"]) - len(trusted)
    if ignored:
        why.append(f"0 — благодарности новичков не учтены: {ignored}")
    kb = min(40.0, sum(8 * decay(at, now) for at in s["kb"]))
    if s["kb"]:
        pts += kb
        why.append(f"+{_n(kb)} — материалы в базе знаний: {len(s['kb'])}")
    buyers: dict[int, datetime] = {}
    for d in s["deals"]:
        buyers[d["buyer"]] = max(d["at"], buyers.get(d["buyer"], d["at"]))
    deals = sum(6 * decay(at, now) for at in buyers.values())
    if buyers:
        pts += deals
        why.append(f"+{_n(deals)} — заказчики с оценкой 4 и выше: {len(buyers)}")
    weeks = min(8, int(s["weeks"]))
    if weeks:
        pts += weeks
        why.append(f"+{weeks} — недель с участием из последних восьми: {weeks}")
    people = len({t["from"] for t in honest} | set(buyers))
    ring = len(trusted) >= MIN_PEOPLE and len(trusted) - len(honest) > len(trusted) / 2
    missing = []
    if people < MIN_PEOPLE and len(s["kb"]) < KB_INSTEAD_OF_PEOPLE:
        missing.append(f"помочь ещё {MIN_PEOPLE - people} участникам")
    if weeks < MIN_WEEKS:
        missing.append(f"участвовать ещё {MIN_WEEKS - weeks} нед.")
    if ring:
        why.append("⚠️ большинство благодарностей взаимные — похоже на обмен")
    return {"score": _n(pts), "why": why, "people": people, "ring": ring, "missing": missing,
            "ready": not missing and not ring}


def node_score(s: dict[str, Any], now: datetime) -> dict[str, Any]:
    """connects: {a, b, at, results: [итог стороны]}; wins: [дата удачи]."""
    why: list[str] = []
    pts, people, used, counted, proven = 0.0, set(), {}, 0, 0
    value = {"deal": 15, "useful": 8}
    for c in sorted(s["connects"], key=lambda c: c["at"]):
        if max(used.get(c["a"], 0), used.get(c["b"], 0)) >= PER_PERSON_CONNECTS:
            continue
        results = [r for r in c["results"] if r]
        if len(results) == 2 and set(results) == {"none"}:
            continue
        for p in (c["a"], c["b"]):
            used[p] = used.get(p, 0) + 1
            people.add(p)
        counted += 1
        got = sum(value.get(r, 0) for r in results)
        proven += bool(got)
        pts += (5 + got) * decay(c["at"], now)
    if counted:
        why.append(f"+{_n(pts)} — состоявшиеся знакомства: {counted}, с подтверждённой пользой: {proven}")
    wins = sum(3 * decay(at, now) for at in s["wins"][:5])
    if s["wins"]:
        pts += wins
        why.append(f"+{_n(wins)} — собственные знакомства с результатом: {len(s['wins'])}")
    missing = []
    if len(people) < MIN_PEOPLE:
        missing.append(f"познакомить ещё {MIN_PEOPLE - len(people)} участников")
    if not proven:
        missing.append("хотя бы одно знакомство с подтверждённой пользой")
    return {"score": _n(pts), "why": why, "people": len(people), "ring": False, "missing": missing,
            "ready": not missing}


async def collect(pool: asyncpg.Pool, community_id: int, now: datetime | None = None,
                  only: int | None = None) -> dict[int, dict[str, Any]]:
    """Сигналы за окно по всем участникам (или по одному). Только записанные
    события: переписку оценка не читает."""
    now = now or datetime.now(timezone.utc)
    since = now - timedelta(days=WINDOW_DAYS)
    trust_before = now - timedelta(days=TRUST_DAYS)
    out: dict[int, dict[str, Any]] = {}

    def at(tg: int) -> dict[str, Any]:
        return out.setdefault(int(tg), empty_signals())

    rows = await pool.fetch(
        """SELECT e.from_user_id AS f, e.to_user_id AS t, COUNT(*) AS n, MAX(e.created_at) AS at,
                  COALESCE(BOOL_OR(g.joined_at < $3 AND g.messages >= $4 AND NOT g.banned), FALSE) AS trusted,
                  EXISTS (SELECT 1 FROM cb_reputation_events b WHERE b.community_id=$1
                          AND b.from_user_id=e.to_user_id AND b.to_user_id=e.from_user_id
                          AND b.created_at >= $2) AS mutual
           FROM cb_reputation_events e
           LEFT JOIN cb_members g ON g.community_id=e.community_id AND g.tg_user_id=e.from_user_id
           WHERE e.community_id=$1 AND e.created_at >= $2 AND ($5::bigint IS NULL OR e.to_user_id=$5)
           GROUP BY e.from_user_id, e.to_user_id""",
        community_id, since, trust_before, TRUST_MESSAGES, only)
    for r in rows:
        at(r["t"])["thanks"].append({"from": int(r["f"]), "n": int(r["n"]), "at": r["at"],
                                     "trusted": bool(r["trusted"]), "mutual": bool(r["mutual"])})
    for r in await pool.fetch(
            """SELECT c.tg, a.created_at AS at FROM cb_kb_articles a, unnest(a.contributors) AS c(tg)
               WHERE a.community_id=$1 AND a.status='active' AND a.created_at >= $2
                 AND ($3::bigint IS NULL OR c.tg=$3)""", community_id, since, only):
        at(r["tg"])["kb"].append(r["at"])
    for r in await pool.fetch(
            """SELECT o.seller_tg AS tg, o.buyer_tg AS buyer, o.completed_at AS at
               FROM cb_orders o
               JOIN cb_reviews v ON v.order_id=o.id AND v.author_tg=o.buyer_tg AND v.stars >= 4 AND NOT v.hidden
               JOIN cb_members b ON b.community_id=o.community_id AND b.tg_user_id=o.buyer_tg
               WHERE o.community_id=$1 AND o.status='completed' AND o.completed_at >= $2
                 AND b.joined_at < $3 AND b.messages >= $4 AND NOT b.banned
                 AND ($5::bigint IS NULL OR o.seller_tg=$5)""",
            community_id, since, trust_before, TRUST_MESSAGES, only):
        at(r["tg"])["deals"].append({"buyer": int(r["buyer"]), "at": r["at"]})
    for r in await pool.fetch(
            """SELECT tg_user_id AS tg, COUNT(DISTINCT date_trunc('week', day)) AS w FROM cb_core_activity
               WHERE community_id=$1 AND day >= $2::date AND ($3::bigint IS NULL OR tg_user_id=$3)
               GROUP BY tg_user_id""", community_id, (now - timedelta(days=55)).date(), only):
        at(r["tg"])["weeks"] = int(r["w"])
    for r in await pool.fetch(
            """SELECT c.* FROM cb_connects c
               JOIN cb_members a ON a.community_id=c.community_id AND a.tg_user_id=c.a_tg
               JOIN cb_members b ON b.community_id=c.community_id AND b.tg_user_id=c.b_tg
               WHERE c.community_id=$1 AND c.status='accepted' AND c.created_at >= $2
                 AND a.joined_at < $3 AND a.messages >= $4 AND NOT a.banned
                 AND b.joined_at < $3 AND b.messages >= $4 AND NOT b.banned
                 AND ($5::bigint IS NULL OR c.broker_tg=$5)""",
            community_id, since, trust_before, TRUST_MESSAGES, only):
        at(r["broker_tg"])["connects"].append({"a": int(r["a_tg"]), "b": int(r["b_tg"]), "at": r["created_at"],
                                               "results": [r["a_result"], r["b_result"]]})
    for r in await pool.fetch(
            """SELECT t.tg, i.outcome_at AS at FROM cb_intros i, unnest(ARRAY[i.from_tg, i.to_tg]) AS t(tg)
               WHERE i.community_id=$1 AND i.outcome IN ('deal','project','hire') AND i.outcome_at >= $2
                 AND ($3::bigint IS NULL OR t.tg=$3)""", community_id, since, only):
        at(r["tg"])["wins"].append(r["at"])
    return out
