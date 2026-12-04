"""Read-only search through an owner's recorded operation outcomes."""
VERDICTS = {
    "ok": ["ok", "done", "success"],
    "failed": ["failed", "error"],
    "skipped": ["skipped", "deferred"],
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
            SELECT ol.id AS entry_id, ol.op_id, ol.step_num, ol.target, ol.status, ol.message,
                   ol.created_at, oq.owner_id, oq.op_type, oq.label
            FROM (SELECT id, created_at FROM matching ORDER BY created_at DESC,id DESC LIMIT $2 OFFSET $3) p
            JOIN operation_log ol ON ol.id=p.id
            JOIN operation_queue oq ON oq.id=ol.op_id
        )
        SELECT t.total, page.*
        FROM (SELECT count(*) AS total FROM matching) t LEFT JOIN page ON true
        ORDER BY created_at DESC, entry_id DESC
    """, owner_id, limit, offset, query, VERDICTS.get(verdict))
    entries = []
    for row in rows:
        if row["entry_id"] is not None:
            entry = dict(row)
            del entry["total"]
            entries.append(entry)
    return entries, int(rows[0]["total"])
