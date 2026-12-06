"""Owner-scoped optional action reads for already completed operation notices."""
from __future__ import annotations

import logging

from services import op_chain, op_quick_actions

log = logging.getLogger(__name__)
BATCH_LIMIT = 20
# Keep at most 640 KiB of serialized action input in a batch. Exceptional
# receipts still use the old one-row-at-a-time path; never clip their JSON.
_BATCH_ROW_BYTES = 32 * 1024

_BATCH_SQL = """
    SELECT q.id,
        CASE WHEN size.fits THEN q.params END AS params,
        CASE WHEN size.fits THEN q.result END AS result,
        size.fits
      FROM unnest($2::bigint[], $3::text[], $4::text[], $5::timestamptz[])
        AS observed(id, op_type, status, finished_at)
      JOIN operation_queue q ON q.id = observed.id AND q.owner_id = $1
        AND q.op_type = observed.op_type AND q.status = observed.status
        AND q.finished_at = observed.finished_at
      CROSS JOIN LATERAL (
        SELECT COALESCE(octet_length(q.params::text), 0)::bigint
             + COALESCE(octet_length(q.result::text), 0) <= $6::integer AS fits
      ) size
"""

_SINGLE_SQL = """
    SELECT params, result FROM operation_queue
      WHERE owner_id=$1 AND id=$2 AND op_type=$3 AND status=$4 AND finished_at=$5
"""


async def load_batch(pool, owner_id: int, operations: list[dict]) -> dict:
    """Read action context once for the unseen portion of the current tick."""
    if not operations:
        return {}
    operations = operations[:BATCH_LIMIT]
    try:
        rows = await pool.fetch(
            _BATCH_SQL, owner_id,
            [op["id"] for op in operations], [op["op_type"] for op in operations],
            [op["status"] for op in operations], [op["finished_at"] for op in operations],
            _BATCH_ROW_BYTES,
        )
        return {row["id"]: row for row in rows}
    except Exception:
        # Optional metadata must not prevent the completion itself from arriving.
        # Don't hammer an unavailable DB with one extra request per operation.
        log.debug("miniapp/events: чтение быстрых действий пачкой недоступно")
        return {}


async def actions_for(pool, owner_id: int, op: dict, batch: dict) -> list:
    try:
        row = batch.get(op["id"])
        if row is None:
            return []
        if not row["fits"]:
            row = await pool.fetchrow(
                _SINGLE_SQL, owner_id, op["id"], op["op_type"], op["status"], op["finished_at"])
            if row is None:
                return []
        return op_quick_actions.suggest(
            op["op_type"], op["status"], op_chain.as_dict(row["result"]),
            op_id=op["id"], params=op_chain.as_dict(row["params"]),
        )
    except Exception:
        # One malformed receipt (or large receipt lookup failure) doesn't affect
        # the other completions, even when their inputs were read together.
        log.debug("miniapp/events: быстрые действия op=%s недоступны", op.get("id"))
        return []
