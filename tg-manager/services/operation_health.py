"""Отчёт о сбоях операций: что упало, что зависло, что прошло без итога.

Жалоба владельца 21.12.2026: «операции падают с ошибками или не исполняются и
зависают, данные об операциях практически отсутствуют». Список операций в
мини-аппе показывает их по одной, но ответить на вопрос «что у меня ломается»
он не может: нужно открыть десятки карточек. Этот отчёт сводит операции
владельца за сутки или неделю по типам:

* упали (failed) и закончились частично (partial);
* зависли: идут дольше, чем им разрешено (тот же порог, что у сторожа
  исполнителя, `op_worker.stuck_after_s`), числятся запущенными у процесса,
  который перестал отвечать (хартбит молчит дольше `_EXECUTOR_DEAD_S`), или
  ждут запуска дольше 15 минут;
* цели без итога: строки журнала, у которых нет ни сохранённого, ни выведенного
  кода (`outcome_codes.sql_outcome`), то есть по ним не известно, что
  произошло;
* самые частые тексты ошибок операций и самые частые причины по целям
  (коды итога журнала: приватность, флуд, заблокировали бота…);
* фоновая работа: прогрев в чатах, активность аккаунтов и сетка контента
  действуют в Telegram мимо очереди операций, поэтому в списке операций их
  нет. Каждый движок пишет свой журнал с итогом, и отчёт сводит их: сколько
  действий прошло, сколько упало и самая частая ошибка.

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

# executor_gone: операция числится запущенной, а процесс, который её взял
# (claimed_by), молчит дольше окна хартбита ($2 — op_worker._EXECUTOR_DEAD_S).
# Такую сторож вернёт в очередь только через _STALE_RUNNING_TIMEOUT_MIN, а по
# порогу stuck_after_s (часы) отчёт не назвал бы её зависшей никогда.
IN_FLIGHT_SQL = """
SELECT q.id, q.op_type, q.status, q.started_at, q.created_at, q.scheduled_for,
       (q.status = 'running' AND q.claimed_by IS NOT NULL AND NOT EXISTS (
           SELECT 1 FROM process_heartbeats ph
            WHERE ph.worker_id = q.claimed_by
              AND ph.last_seen > now() - make_interval(secs => $2::float8)
       )) AS executor_gone
  FROM operation_queue q
 WHERE q.owner_id = $1 AND q.status IN ('running', 'pending')
 ORDER BY q.id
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

# Причины по целям: коды итога строк журнала (сохранённые или выведенные из
# текста), кроме успеха и пропусков. Сводка операции («✅ Добавлено 1/2…»,
# «доставлено 1 из 3») причину не называет — её называет журнал по целям.
_OUTCOME = _outcomes.sql_outcome("l.")
_NOT_A_FAILURE = (_outcomes.OK, _outcomes.ALREADY_MEMBER,
                  _outcomes.SKIPPED_DEDUP, _outcomes.SKIPPED_OPT_OUT)
REASONS_SQL = f"""
SELECT q.op_type, {_OUTCOME} AS code, COUNT(*)::int AS n
  FROM operation_log l
  JOIN operation_queue q ON q.id = l.op_id
 WHERE q.owner_id = $1 AND q.created_at >= now() - make_interval(days => $2::int)
   AND {_OUTCOME} IS NOT NULL
   AND {_OUTCOME} NOT IN ({", ".join(f"'{c}'" for c in _NOT_A_FAILURE)})
 GROUP BY 1, 2
 ORDER BY n DESC, 1, 2
 LIMIT 10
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


# Фоновые движки: свой журнал у каждого, владелец — через аккаунт или сетку.
# Пропуски прогрева (status='skipped') — не действия, их не считаем.
BACKGROUND_SQL = """
WITH acts AS (
  SELECT 'activity'::text AS engine, l.success AS ok, l.error AS err
    FROM resource_activity_log l
    JOIN tg_accounts a ON a.id = l.account_id
   WHERE a.owner_id = $1
     AND l.performed_at >= now() - make_interval(days => $2::int)
  UNION ALL
  SELECT 'chat_warmup', w.status = 'ok', NULLIF(w.reason, '')
    FROM chat_warmup_log w
   WHERE w.owner_id = $1 AND w.status IN ('ok', 'error')
     AND w.created_at >= now() - make_interval(days => $2::int)
  UNION ALL
  SELECT 'content_mesh', q.status = 'sent', q.error_msg
    FROM mesh_queue q
    JOIN content_meshes m ON m.id = q.mesh_id
   WHERE m.owner_id = $1 AND q.status IN ('sent', 'error')
     AND COALESCE(q.sent_at, q.created_at) >= now() - make_interval(days => $2::int)
)
SELECT engine,
       COUNT(*) FILTER (WHERE ok)::int AS ok,
       COUNT(*) FILTER (WHERE NOT ok)::int AS failed,
       mode() WITHIN GROUP (ORDER BY LEFT(err, 160))
         FILTER (WHERE NOT ok AND err IS NOT NULL) AS error
  FROM acts
 GROUP BY engine
"""

ENGINE_LABELS = {
    "chat_warmup": "Прогрев в чатах",
    "activity": "Активность аккаунтов",
    "content_mesh": "Сетка контента",
}


def background(rows) -> list[dict]:
    """Строки фоновой работы по движкам, где больше всего сбоев — сверху."""
    out = [{"engine": r["engine"],
            "label": ENGINE_LABELS.get(r["engine"], r["engine"]),
            "ok": int(r["ok"] or 0), "failed": int(r["failed"] or 0),
            "error": r["error"] or ""}
           for r in rows if (r["ok"] or r["failed"])]
    return sorted(out, key=lambda x: (x["failed"], x["ok"]), reverse=True)


def stuck_ids(rows, stuck_after, now: datetime | None = None) -> dict[str, int]:
    """Сколько операций каждого типа зависло. stuck_after(op_type) -> секунды."""
    now = now or datetime.now(UTC)
    stuck: dict[str, int] = {}
    for r in rows:
        if r["status"] == "running" and r.get("executor_gone"):
            # Процесс, взявший операцию, умер: она не идёт, хоть и числится.
            stuck[r["op_type"]] = stuck.get(r["op_type"], 0) + 1
            continue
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


def reasons(rows, label) -> list[dict]:
    """Самые частые причины по целям: тип операции, код итога и его подпись."""
    return [{"op_type": r["op_type"], "label": label(r["op_type"]), "code": r["code"],
             "reason": _outcomes.label(r["code"]) or r["code"], "count": int(r["n"])}
            for r in rows if r["code"]]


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
