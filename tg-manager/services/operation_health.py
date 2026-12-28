"""Отчёт о сбоях операций: что упало, что зависло, что прошло без итога.

Жалоба владельца 21.12.2026: «операции падают с ошибками или не исполняются и
зависают, данные об операциях практически отсутствуют». Список операций в
мини-аппе показывает их по одной, но ответить на вопрос «что у меня ломается»
он не может: нужно открыть десятки карточек. Этот отчёт сводит операции
владельца за сутки или неделю по типам:

* упали (failed) и закончились частично (partial);
* зависли: исполнитель, взявший операцию, перестал отмечаться (умер), или
  она идёт дольше, чем ей разрешено (`op_worker.stuck_after_s`), или ждёт
  запуска дольше 15 минут;
* цели без итога: строки журнала, у которых нет ни сохранённого, ни выведенного
  кода (`outcome_codes.sql_outcome`), то есть по ним не известно, что
  произошло;
* самые частые причины по целям (код итога строки журнала) и тексты ошибок
  упавших операций;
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

# executor_dead — исполнитель, взявший операцию, перестал отмечаться в
# process_heartbeats дольше $2 секунд (тот же признак, по которому сторож
# возвращает операции умерших процессов, op_worker._DEAD_OWNER_SQL). Такая
# операция зависла сразу, а не через порог её типа (для инвайта — часы).
IN_FLIGHT_SQL = """
SELECT q.id, q.op_type, q.status, q.started_at, q.created_at, q.scheduled_for,
       (q.status = 'running' AND q.claimed_by IS NOT NULL AND NOT EXISTS (
          SELECT 1 FROM process_heartbeats ph
           WHERE ph.worker_id = q.claimed_by
             AND ph.last_seen > now() - make_interval(secs => $2::int))) AS executor_dead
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

# Причина — одним выражением по обеим колонкам (op_status.sql_error_reason).
_REASON = _op_status.sql_error_reason()
TOP_ERRORS_SQL = f"""
SELECT op_type, LEFT({_REASON}, 160) AS error, COUNT(*)::int AS n
  FROM operation_queue
 WHERE owner_id = $1 AND created_at >= now() - make_interval(days => $2::int)
   AND status = 'failed'
   AND {_REASON} IS NOT NULL
 GROUP BY 1, 2
 ORDER BY n DESC
 LIMIT 10
"""


# Причины по целям: у частичной операции текст операции — её сводка
# («Добавлено 1 из 2…»), а не причина. Причина живёт в строках журнала: код
# итога цели (сохранённый или выведенный, outcome_codes.sql_outcome). Успех,
# «уже в чате» и пропуски — не сбой.
_NOT_A_FAILURE = ("ok", "already_member", "join_requested", "skipped_dedup", "skipped_opt_out")
TARGET_REASONS_SQL = f"""
SELECT q.op_type, {_outcomes.sql_outcome("l.")} AS code, COUNT(*)::int AS n
  FROM operation_log l
  JOIN operation_queue q ON q.id = l.op_id
 WHERE q.owner_id = $1 AND q.created_at >= now() - make_interval(days => $2::int)
   AND {_outcomes.sql_outcome("l.")} IS NOT NULL
   AND {_outcomes.sql_outcome("l.")} NOT IN ({", ".join("'" + c + "'" for c in _NOT_A_FAILURE)})
 GROUP BY 1, 2
 ORDER BY n DESC
 LIMIT 10
"""


def target_reasons(rows, label) -> list[dict]:
    """Причины сбоев по целям: тип операции, причина словами, сколько целей."""
    return [{"op_type": r["op_type"], "label": label(r["op_type"]), "code": r["code"],
             "reason": _outcomes.label(r["code"]) or r["code"], "count": int(r["n"])}
            for r in rows]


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
  SELECT 'account_sales', s.status = 'ok', NULLIF(s.last_reason, '')
    FROM account_sales_outcomes s
    CROSS JOIN LATERAL generate_series(1, LEAST(s.n, 100000)) AS one
   WHERE s.owner_id = $1 AND s.status IN ('ok', 'error')
     AND s.day >= (now() - make_interval(days => $2::int))::date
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
    "account_sales": "Менеджер продаж на аккаунтах",
}


def background(rows) -> list[dict]:
    """Строки фоновой работы по движкам, где больше всего сбоев — сверху.

    Прогрев в чатах, переведённый в очередь (S1), считается как обычные
    операции — здесь его нет, иначе ходы посчитались бы дважды."""
    from services import activity_engine, chat_warmup, content_mesh
    queued = ({"chat_warmup"} if chat_warmup.via_queue() else set()) | (
        {"activity"} if activity_engine.via_queue() else set()) | (
        {"content_mesh"} if content_mesh.via_queue() else set())
    rows = [r for r in rows if r["engine"] not in queued]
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
        if r["status"] == "running":
            if r.get("executor_dead"):
                stuck[r["op_type"]] = stuck.get(r["op_type"], 0) + 1
                continue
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
