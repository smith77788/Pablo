"""Ферма отлёжки: одна постоянная операция вместо новой на каждый проход.

Жалоба владельца 25.12.2026: «ферма отлёжки до сих пор спамит сотнями операций
ежедневно». Фоновый цикл ставил новую строку очереди на каждый проход — до
96 «отлёжек» в сутки, и ещё по одной на каждый прогон создания и выдачи.

Теперь у работы фермы одна строка: отлёжка — одна на владельца, создание — одна
на задание, выдача — одна на заказ. Новый проход возвращает в очередь ту же
операцию (номер прежний, журнал копится), а не заводит соседнюю.

Не переиспользуются:
  * отменённая владельцем: отмену не переписываем;
  * закрытая меньше минуты назад: исполнитель ещё дописывает её итог;
  * с несохранённым итогом (dead_letter_receipt_due_at): журнал — единственное
    свидетельство сделанного;
  * повторы и копии: у них своя родословная.
"""
from __future__ import annotations

from services import op_status

# Тип операции → ключ params, которым различаются постоянные операции владельца.
KEYS: dict[str, str | None] = {"farm_tend": None, "farm_create": "job_id", "farm_transfer": "order_id"}
_PLAIN_PARAMS = frozenset({"scheduled", "asked", "job_id", "order_id"})
_LINEAGE = ("template_id", "scenario_id", "workflow_id", "run_id",
            "retry_of", "retry_of_op", "source_op_id", "cloned_from_op")
_LINEAGE_SQL = "ARRAY[" + ",".join(f"'{k}'" for k in _LINEAGE) + "]"
SETTLE_S = 60
JOURNAL_KEEP_DAYS = 7


def scope(op_type: str, params: dict) -> str | None:
    """Значение ключа постоянной операции; None — это не обычный проход фермы."""
    if op_type not in KEYS or not set(params) <= _PLAIN_PARAMS:
        return None
    key = KEYS[op_type]
    if key is None:
        return ""
    value = params.get(key)
    return str(value) if type(value) is int and value > 0 else None


def _same_key_sql(op_type: str, param: str) -> str:
    key = KEYS[op_type]
    return f"COALESCE(params->>'{key}', '') = {param}" if key else f"{param} = ''"


async def admit(conn, owner_id: int, op_type: str, value: str) -> tuple[int, bool] | None:
    """Внутри транзакции постановки: (op_id, можно_вернуть_в_очередь) или None.

    ``False`` — такая операция уже в работе. ``True`` — строка заперта, в очередь
    её возвращает сама шина (после своих гейтов). None — переиспользовать нечего,
    шина заводит первую строку.
    """
    await conn.execute("SELECT pg_advisory_xact_lock(hashtextextended($1, 0))",
                       f"farm-standing|{owner_id}|{op_type}|{value}")
    same = _same_key_sql(op_type, "$3::text")
    live = await conn.fetchval(
        f"SELECT id FROM operation_queue WHERE owner_id=$1 AND op_type=$2 AND {same} "
        f"AND status IN {op_status.sql_in_flight_list()} ORDER BY id LIMIT 1",
        owner_id, op_type, value)
    if live is not None:
        return int(live), False
    # Берём только САМУЮ свежую операцию: если её отменили или она ещё
    # закрывается, старую из-под неё не поднимаем.
    last = await conn.fetchrow(
        f"""SELECT id, status, journal_pruned,
                   (finished_at IS NOT NULL
                    AND finished_at < now() - make_interval(secs => {SETTLE_S})
                    AND dead_letter_receipt_due_at IS NULL) AS settled
              FROM operation_queue
             WHERE owner_id=$1 AND op_type=$2 AND {same}
               AND NOT (params ?| {_LINEAGE_SQL})
             ORDER BY created_at DESC, id DESC LIMIT 1 FOR UPDATE""",
        owner_id, op_type, value)
    if last is None or not last["settled"] or last["status"] == op_status.CANCELLED:
        return None
    op_id = int(last["id"])
    # Журнал постоянной операции не растёт вечно. Остаток уже урезанного
    # уборкой журнала снимаем целиком: дальше он снова полный.
    await conn.execute(
        "DELETE FROM operation_log WHERE op_id=$1 "
        "AND ($2::boolean OR created_at < now() - make_interval(days => $3))",
        op_id, bool(last["journal_pruned"]), JOURNAL_KEEP_DAYS)
    return op_id, True


async def busy(pool, owner_id: int, op_type: str, value: int | None = None) -> bool:
    """Операция идёт или закрылась только что: фоновый цикл ждёт следующего такта."""
    return bool(await pool.fetchval(
        f"SELECT 1 FROM operation_queue WHERE owner_id=$1 AND op_type=$2 "
        f"AND {_same_key_sql(op_type, '$3::text')} "
        f"AND (status IN {op_status.sql_in_flight_list()} "
        f"     OR finished_at > now() - make_interval(secs => {SETTLE_S})) LIMIT 1",
        owner_id, op_type, "" if value is None else str(value)))


def hide_superseded_sql(types_param: str) -> str:
    """Условие списка «Операции»: прошлые проходы, накопленные до единой операции.

    Строка остаётся в базе и видна по фильтру своего типа; по умолчанию список
    показывает только последнюю операцию каждой работы фермы.
    """
    same = " AND ".join(
        f"newer.params->>'{key}' IS NOT DISTINCT FROM oq.params->>'{key}'"
        for key in KEYS.values() if key)
    return (f" AND NOT (oq.op_type = ANY({types_param}::text[])"
            f" AND oq.status IN {op_status.sql_terminal_list()}"
            f" AND NOT (oq.params ?| {_LINEAGE_SQL})"
            " AND EXISTS (SELECT 1 FROM operation_queue newer"
            " WHERE newer.owner_id=oq.owner_id AND newer.op_type=oq.op_type"
            f" AND {same} AND NOT (newer.params ?| {_LINEAGE_SQL})"
            " AND (newer.created_at, newer.id) > (oq.created_at, oq.id)))")


async def day_note(pool, owner_id: int) -> str:
    """Подпись строки отлёжки: подтверждённые публикации и проверки ботов фермы за сутки (журнал постов)."""
    row = await pool.fetchrow(
        """SELECT count(*) FILTER (WHERE l.source IS DISTINCT FROM 'heartbeat'
                                     AND l.scheduled IS NOT TRUE) AS posts,
                  count(*) FILTER (WHERE l.source='heartbeat') AS bot_checks
             FROM farm_resources r JOIN farm_post_log l ON l.resource_id=r.id
            WHERE r.owner_id=$1 AND l.owner_id=$1 AND l.ok
              AND l.posted_at > now() - interval '24 hours' AND l.posted_at <= now()""", owner_id)
    return f"За сутки публикаций: {row['posts']}, проверок ботов: {row['bot_checks']}"
