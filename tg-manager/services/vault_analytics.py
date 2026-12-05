"""Аналитика диалогов Хранилища: чистая свёртка над сохранёнными сообщениями.

Хранилище уже архивирует бизнес-переписку (vault_messages: direction, msg_date,
chat_id). Раньше это был только архив — без разреза «как идёт общение». Здесь —
детерминированная аналитика без БД/сети: объёмы, охват собеседников, скорость
ответа владельца, часы активности. Выборку делает эндпоинт, сюда передаёт строки.
"""
from __future__ import annotations

from statistics import median


def _ts(v) -> float | None:
    """Приводит datetime | epoch-число | None к секундам (float) или None."""
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    try:
        return v.timestamp()  # datetime
    except Exception:
        return None


def analyze_dialogs(rows) -> dict:
    """rows: список {chat_id, direction('in'|'out'), msg_date}. Возвращает сводку.

    reply-time: для каждого диалога берём первое входящее, на которое владелец
    ответил (следующее 'out' позже по времени), и считаем задержку. Медиана по
    диалогам устойчивее среднего к выбросам (один ночной ответ не портит картину).
    """
    total = incoming = outgoing = 0
    by_chat: dict = {}
    hour_hist = [0] * 24
    for r in rows or []:
        d = (r.get("direction") or "in").lower()
        ts = _ts(r.get("msg_date"))
        cid = r.get("chat_id")
        total += 1
        if d == "out":
            outgoing += 1
        else:
            incoming += 1
        if ts is not None:
            # локальный час не знаем — используем UTC-час; для «когда пишут» хватает
            import datetime as _dt
            hour_hist[_dt.datetime.utcfromtimestamp(ts).hour] += 1
        by_chat.setdefault(cid, []).append((ts, d))

    # Топ-собеседники по объёму переписки (важные контакты для CRM).
    names: dict = {}
    counts: dict = {}
    for r in rows or []:
        cid = r.get("chat_id")
        counts[cid] = counts.get(cid, 0) + 1
        nm = r.get("peer_name") or r.get("peer_username")
        if nm and not names.get(cid):
            names[cid] = nm
    top_peers = [
        {"chat_id": cid, "name": names.get(cid), "count": counts[cid]}
        for cid in sorted(counts, key=lambda c: -counts[c])[:5]
    ]

    dialogs = len(by_chat)
    replied = 0
    response_secs: list[float] = []
    for cid, msgs in by_chat.items():
        seq = sorted((t, d) for t, d in msgs if t is not None)
        # первое входящее, за которым позже есть исходящее
        first_in = next((t for t, d in seq if d == "in"), None)
        if first_in is None:
            continue
        first_out_after = next((t for t, d in seq if d == "out" and t >= first_in), None)
        if first_out_after is not None:
            replied += 1
            response_secs.append(first_out_after - first_in)

    dialogs_with_in = sum(
        1 for msgs in by_chat.values() if any(d == "in" for _, d in msgs))
    unanswered = max(0, dialogs_with_in - replied)
    reply_rate = round(replied / dialogs_with_in * 100, 1) if dialogs_with_in else None
    avg_resp_min = round(median(response_secs) / 60, 1) if response_secs else None
    busiest_hour = max(range(24), key=lambda h: hour_hist[h]) if total else None

    return {
        "total": total,
        "incoming": incoming,
        "outgoing": outgoing,
        "dialogs": dialogs,
        "replied_dialogs": replied,
        "unanswered_dialogs": unanswered,
        "reply_rate_pct": reply_rate,
        "median_response_min": avg_resp_min,
        "busiest_hour": busiest_hour,
        "top_peers": top_peers,
    }


def response_stats(rows) -> dict:
    """Скорость ответа внутри одного диалога, в обе стороны.

    rows — сообщения диалога по времени: {direction, msg_date}. Серия подряд
    идущих сообщений одной стороны считается одним «ходом»; задержка ответа —
    от ПЕРВОГО сообщения серии до первого сообщения другой стороны. Так десять
    сообщений клиента подряд не превращаются в десять «быстрых ответов».

    owner_unanswered — серии клиента, после которых вы так и не написали
    (последняя серия, если она за клиентом, сюда входит).
    """
    turns: list[tuple[str, float]] = []
    for r in rows or []:
        d = (r.get("direction") or "in").lower()
        ts = _ts(r.get("msg_date"))
        if ts is None:
            continue
        if not turns or turns[-1][0] != d:
            turns.append((d, ts))
    owner: list[float] = []
    peer: list[float] = []
    for (d1, t1), (d2, t2) in zip(turns, turns[1:]):
        if d1 == "in" and d2 == "out":
            owner.append(max(0.0, t2 - t1))
        elif d1 == "out" and d2 == "in":
            peer.append(max(0.0, t2 - t1))
    unanswered = 1 if turns and turns[-1][0] == "in" else 0
    return {
        "owner_reply_median_min": round(median(owner) / 60, 1) if owner else None,
        "peer_reply_median_min": round(median(peer) / 60, 1) if peer else None,
        "owner_replies": len(owner),
        "owner_unanswered": unanswered,
        "turns": len(turns),
    }


# Group messages once for the per-chat and per-hour rollups. The chat/date
# index then gives the first reply and the latest known name of only five
# peers. Everything is read from the same statement snapshot.
_DIALOG_REPORT = """
WITH window_bounds AS (
    SELECT statement_timestamp() AS ends, statement_timestamp() - make_interval(days => $2) AS starts
), grouped AS MATERIALIZED (
    SELECT chat_id, EXTRACT(HOUR FROM msg_date AT TIME ZONE 'UTC')::int AS hour,
           GROUPING(chat_id) AS hour_row,
           COUNT(*) AS messages,
           COUNT(*) FILTER (WHERE lower(direction) = 'out') AS outgoing,
           MIN(msg_date) FILTER (WHERE lower(direction) IN ('in', '')) AS first_in
    FROM vault_messages CROSS JOIN window_bounds
    WHERE owner_id = $1 AND msg_date > starts AND msg_date <= ends
    GROUP BY GROUPING SETS ((chat_id), (EXTRACT(HOUR FROM msg_date AT TIME ZONE 'UTC')::int))
), replies AS (
    SELECT g.*, EXTRACT(EPOCH FROM answered.msg_date - g.first_in)::double precision AS latency
    FROM grouped g CROSS JOIN window_bounds w
    LEFT JOIN LATERAL (
        SELECT m.msg_date
        FROM vault_messages m
        WHERE m.owner_id = $1 AND m.chat_id = g.chat_id AND m.msg_date >= g.first_in
          AND m.msg_date <= w.ends AND lower(m.direction) = 'out'
        ORDER BY m.msg_date
        LIMIT 1
    ) answered ON true
    WHERE g.hour_row = 0
), peers AS (
    SELECT t.chat_id, t.messages, n.name
    FROM (
        SELECT chat_id, messages
        FROM grouped
        WHERE hour_row = 0
        ORDER BY messages DESC, chat_id
        LIMIT 5
    ) t CROSS JOIN window_bounds w
    LEFT JOIN LATERAL (
        SELECT COALESCE(NULLIF(m.peer_name, ''), NULLIF(m.peer_username, '')) AS name
        FROM vault_messages m
        WHERE m.owner_id = $1 AND m.chat_id = t.chat_id AND m.msg_date > w.starts
          AND m.msg_date <= w.ends
          AND (NULLIF(m.peer_name, '') IS NOT NULL OR NULLIF(m.peer_username, '') IS NOT NULL)
        ORDER BY m.msg_date DESC, m.msg_id DESC
        LIMIT 1
    ) n ON true
)
SELECT COALESCE(SUM(messages), 0)::bigint AS total,
       COALESCE(SUM(outgoing), 0)::bigint AS outgoing,
       COUNT(*) AS dialogs, COUNT(first_in) AS with_in, COUNT(latency) AS replied,
       percentile_cont(0.5) WITHIN GROUP (ORDER BY latency) AS median_seconds,
       (SELECT hour FROM grouped WHERE hour_row = 1 ORDER BY messages DESC, hour LIMIT 1) AS hour,
       (SELECT json_agg(json_build_object('chat_id', chat_id, 'name', name, 'count', messages)
                       ORDER BY messages DESC, chat_id) FROM peers) AS peers
FROM replies
"""


async def dialog_report(pool, owner_id: int, days: int) -> dict:
    import json

    r = await pool.fetchrow(_DIALOG_REPORT, owner_id, days)
    peers = r["peers"]
    if isinstance(peers, str):
        peers = json.loads(peers)
    return {
        "days": days,
        "total": r["total"],
        "incoming": r["total"] - r["outgoing"],
        "outgoing": r["outgoing"],
        "dialogs": r["dialogs"],
        "replied_dialogs": r["replied"],
        "unanswered_dialogs": r["with_in"] - r["replied"],
        "reply_rate_pct": round(r["replied"] / r["with_in"] * 100, 1) if r["with_in"] else None,
        "median_response_min": round(r["median_seconds"] / 60, 1) if r["median_seconds"] is not None else None,
        "busiest_hour": r["hour"],
        "top_peers": peers or [],
    }
