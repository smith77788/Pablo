"""Как бизнес выполняет обещания клиентам (план CRM, С5 + Н9, первая версия).

Строка недельной сводки: сколько наших обещаний с прошедшим сроком за 30
дней выполнено вовремя или позже, а сколько так и висит. Клиент запоминает
сорванный срок дольше, чем скидку, — владельцу полезно видеть эту цифру.

Только внутри CRM, никому не показывается. Отменённые обещания и обещания,
срок которых ещё не наступил, не считаются. Без ИИ: SQL и арифметика.
"""
from __future__ import annotations

from typing import Optional

MIN_PROMISES = 5
LOW_RATE = 80

_SQL = """
SELECT CASE WHEN p.due_at > NOW() - INTERVAL '30 days' THEN 'now' ELSE 'prev' END AS period,
       p.status
  FROM crm_promises p
 WHERE p.owner_id = $1 AND p.who = 'us' AND p.due_at IS NOT NULL
   AND p.due_at < NOW() AND p.due_at > NOW() - INTERVAL '60 days'
   AND p.status <> 'cancelled'
"""


def rate(statuses: list[str]) -> dict:
    """{total, kept, broken, pct}. ЧИСТАЯ. Выполнено — status 'done'."""
    total = len(statuses)
    kept = sum(1 for s in statuses if s == "done")
    return {"total": total, "kept": kept, "broken": total - kept,
            "pct": round(100 * kept / total) if total else None}


def line(now: dict, prev: Optional[dict] = None) -> Optional[str]:
    """Строка сводки. None — мало обещаний для вывода. ЧИСТАЯ."""
    if now["total"] < MIN_PROMISES:
        return None
    out = f"🤝 Обещания клиентам за месяц: выполнено {now['kept']} из {now['total']} ({now['pct']}%)"
    if prev and prev["total"] >= MIN_PROMISES:
        out += f", месяцем раньше {prev['pct']}%"
    out += "."
    if now["broken"]:
        out += f" Не выполнено {now['broken']} — они в утреннем плане."
    if now["pct"] < LOW_RATE:
        out += " Клиенты замечают сорванные сроки: стоит обещать реже или с запасом."
    return out


async def weekly_line(pool, owner_id: int) -> Optional[str]:
    rows = await pool.fetch(_SQL, int(owner_id))
    now = rate([r["status"] for r in rows if r["period"] == "now"])
    prev = rate([r["status"] for r in rows if r["period"] == "prev"])
    return line(now, prev)
