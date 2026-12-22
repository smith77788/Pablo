"""Отчёт о сбоях операций: что упало, что зависло, что прошло без итога.

Жалоба владельца 21.12.2026: «операции падают с ошибками или не исполняются и
зависают, данные об операциях практически отсутствуют». Список операций в
мини-аппе показывает их по одной, но ответить на вопрос «что у меня ломается»
он не может: нужно открыть десятки карточек. Этот отчёт сводит операции
владельца за сутки или неделю по типам:

* упали (failed) и закончились частично (partial);
* зависли: идут дольше, чем им разрешено (тот же порог, что у сторожа
  исполнителя, `op_worker.stuck_after_s`), или ждут запуска дольше 15 минут;
* цели без итога: строки журнала, у которых нет ни сохранённого, ни выведенного
  кода (`outcome_codes.sql_outcome`), то есть по ним не известно, что
  произошло;
* самые частые тексты ошибок.

Только чтение и только свои операции (owner_id в каждом запросе).
"""
from __future__ import annotations

from datetime import UTC, datetime

from services import op_status as _op_status
from services import outcome_codes as _outcomes

PERIOD_DAYS = (1, 7)
# Ждёт запуска дольше — очередь не разбирается (как _STUCK_PENDING_MIN у
# алерта исполнителя).
PENDING_STUCK_MIN = 15

COUNTS_SQL = """
SELECT op_type, status, COUNT(*)::int AS n
  FROM operation_queue
 WHERE owner_id = $1 AND created_at >= now() - make_interval(days => $2::int)
 GROUP BY op_type, status
"""

IN_FLIGHT_SQL = """
SELECT id, op_type, status, started_at, created_at, scheduled_for
  FROM operation_queue
 WHERE owner_id = $1 AND status IN ('running', 'pending')
 ORDER BY id
 LIMIT 500
"""

NO_OUTCOME_SQL = f"""
SELECT q.op_type, COUNT(*)::int AS n
  FROM operation_log l
  JOIN operation_queue q ON q.id = l.op_id
 WHERE q.owner_id = $1 AND q.created_at >= now() - make_interval(days => $2::int)
   AND {_outcomes.sql_outcome("l.")} IS NULL
 GROUP BY q.op_type
"""

# Причина — одним выражением по обеим колонкам (op_status.sql_error_reason).
_REASON = _op_status.sql_error_reason()
TOP_ERRORS_SQL = f"""
SELECT op_type, LEFT({_REASON}, 160) AS error, COUNT(*)::int AS n
  FROM operation_queue
 WHERE owner_id = $1 AND created_at >= now() - make_interval(days => $2::int)
   AND status IN ('failed', 'partial')
   AND {_REASON} IS NOT NULL
 GROUP BY 1, 2
 ORDER BY n DESC
 LIMIT 10
"""


def stuck_ids(rows, stuck_after, now: datetime | None = None) -> dict[str, int]:
    """Сколько операций каждого типа зависло. stuck_after(op_type) -> секунды."""
    now = now or datetime.now(UTC)
    stuck: dict[str, int] = {}
    for r in rows:
        if r["status"] == "running":
            started = r["started_at"] or r["created_at"]
            limit = stuck_after(r["op_type"])
        else:
            # Отложенная операция ждёт своего времени, это не застревание.
            started = r["scheduled_for"] or r["created_at"]
            if r["scheduled_for"] and r["scheduled_for"] > now:
                continue
            limit = PENDING_STUCK_MIN * 60
        if started is not None and (now - started).total_seconds() > limit:
            stuck[r["op_type"]] = stuck.get(r["op_type"], 0) + 1
    return stuck


def summarize(counts, stuck: dict[str, int], no_outcome, errors, label) -> dict:
    """Собрать ответ: строки по типам, худшие сверху, и итоги."""
    by_type: dict[str, dict] = {}

    def row(op_type: str) -> dict:
        return by_type.setdefault(op_type, {
            "op_type": op_type, "label": label(op_type), "total": 0,
            "failed": 0, "partial": 0, "stuck": 0, "no_outcome": 0})

    for r in counts:
        item = row(r["op_type"])
        item["total"] += r["n"]
        if r["status"] in ("failed", "partial"):
            item[r["status"]] += r["n"]
    for op_type, n in stuck.items():
        row(op_type)["stuck"] = n
    for r in no_outcome:
        row(r["op_type"])["no_outcome"] = r["n"]
    rows = sorted(by_type.values(),
                  key=lambda x: (x["failed"] + x["stuck"] + x["partial"], x["no_outcome"]),
                  reverse=True)
    totals = {k: sum(x[k] for x in rows)
              for k in ("total", "failed", "partial", "stuck", "no_outcome")}
    return {
        "types": rows,
        "totals": totals,
        "errors": [{"op_type": e["op_type"], "label": label(e["op_type"]),
                    "error": e["error"], "count": e["n"]} for e in errors],
    }
