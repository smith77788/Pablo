"""Read-only search through an owner's recorded operation outcomes."""
from services.op_status import log_statuses_for_target_states
from services.secret_masking import redact_secrets

_MAX_DIAGNOSTIC_TEXT = 8192
_OVERSIZE_DIAGNOSTIC = "Диагностика слишком длинная для безопасного просмотра."


def safe_diagnostic_text(value: str | None, clip: int = _MAX_DIAGNOSTIC_TEXT) -> str | None:
    """Mask recognized credentials before clipping an outbound diagnostic."""
    if value is None or value == "":
        return value
    if len(value) > _MAX_DIAGNOSTIC_TEXT:
        return _OVERSIZE_DIAGNOSTIC[:clip]
    return redact_secrets(value, limit=len(value))[:clip]


VERDICTS = {
    "ok": log_statuses_for_target_states("done"),
    "failed": log_statuses_for_target_states("failed"),
    # Как и раньше, API-фильтр skipped включает также отложенные попытки.
    # Исходный статус строки сохраняется и не превращается в пропуск.
    "skipped": log_statuses_for_target_states("skipped", "deferred"),
}


async def audit_page(pool, owner_id, limit, offset, query, verdict):
    rows = await pool.fetch("""
        WITH matching AS MATERIALIZED (
            SELECT ol.id, ol.created_at
            FROM operation_log ol JOIN operation_queue oq ON oq.id=ol.op_id
            WHERE oq.owner_id=$1 AND ol.created_at > now() - interval '7 days'
              AND ($4='' OR strpos(lower(concat_ws(' ', ol.target, oq.label, oq.op_type, ol.message)), lower($4))>0)
              AND ($5::text[] IS NULL OR lower(ol.status)=ANY($5))
        ), page AS (
            SELECT ol.id, ol.op_id, ol.step_num, ol.target, ol.status, ol.message,
                   ol.created_at, oq.owner_id, oq.op_type, oq.label
            FROM (SELECT id, created_at FROM matching ORDER BY created_at DESC,id DESC LIMIT $2 OFFSET $3) p
            JOIN operation_log ol ON ol.id=p.id
            JOIN operation_queue oq ON oq.id=ol.op_id
        )
        SELECT t.total, p.id AS entry_id, p.op_id, p.step_num, p.target, p.status,
               p.message, p.created_at, p.owner_id, p.op_type, p.label
        FROM (SELECT count(*) AS total FROM matching) t LEFT JOIN page p ON true
        ORDER BY p.created_at DESC, p.id DESC
    """, owner_id, limit, offset, query, VERDICTS.get(verdict))
    entries = []
    for row in rows:
        if row["entry_id"] is not None:
            entry = dict(row)
            del entry["total"]
            for key in ("target", "message", "label"):
                entry[key] = safe_diagnostic_text(entry[key])
            entries.append(entry)
    return entries, int(rows[0]["total"])
