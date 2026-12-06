"""Read-only advisory priority for a single owner's exact session.

The daily background path may defer before claiming a session. This read
does not grant a lease, skip policy checks, or interrupt an open session.
"""
from __future__ import annotations

import asyncio
import json
import logging

from services.factory_roster import PRIVATE_ROSTER_VERSION_KEY, is_private_roster_candidate

log = logging.getLogger(__name__)
FOREGROUND = "Дневной прогрев уступил сессию рабочей задаче"
UNCONFIRMED = "Очередь сессии временно не удалось проверить"
_LOOKUP_TIMEOUT = 0.5
_MAX_ROWS = 32


def _same_session_requested(row, account_id: int) -> bool:
    from services.operation_bus import stopped_account_ids

    params = row["params"]
    if isinstance(params, str):
        params = json.loads(params)
    if not isinstance(params, dict):
        return False
    targets = params.get("account_ids")
    if (not isinstance(targets, list) or not 1 <= len(targets) <= 200
            or any(type(value) is not int or not 0 < value < 2**63 for value in targets)
            or account_id not in targets):
        return False
    if account_id in stopped_account_ids(params.get("stopped_account_ids")):
        return False
    payload = {key: value for key, value in params.items() if key != "stopped_account_ids"}
    if row["op_type"] == "check_accounts_health":
        return (
            payload.keys() <= {"account_ids", "check_spambot", "cross_owner"}
            and payload.get("cross_owner", False) is False
            and payload.get("check_spambot") is False
            and 1 <= len(targets) <= 32
            and len(targets) == row["total_items"]
        )
    if row["op_type"] == "bulk_create_channels":
        return (
            payload.pop(PRIVATE_ROSTER_VERSION_KEY, None) is True
            and len(targets) == len(set(targets))
            and is_private_roster_candidate(payload)
        )
    return False


async def daily_yield_reason(pool, owner_id: int, account_id: int) -> str | None:
    """No session may start from an unconfirmed owner/queue snapshot."""
    if (type(owner_id) is not int or not 0 < owner_id < 2**63
            or type(account_id) is not int or not 0 < account_id < 2**63):
        return UNCONFIRMED
    try:
        rows = await asyncio.wait_for(pool.fetch(
            """SELECT picked.op_type, picked.params, picked.total_items
                 FROM tg_accounts a
            LEFT JOIN LATERAL (
                   SELECT q.op_type, q.params, q.total_items
                     FROM operation_queue q
                    WHERE q.owner_id=$1
                      AND q.status IN ('pending','running')
                      AND (q.scheduled_for IS NULL OR q.scheduled_for <= now())
                      AND q.pause_requested IS NOT TRUE
                      AND q.requires_approval IS NOT TRUE
                      AND ((q.op_type='check_accounts_health'
                            AND q.params->'check_spambot'='false'::jsonb
                            AND COALESCE(q.params->'cross_owner','false'::jsonb)='false'::jsonb)
                           OR (q.op_type='bulk_create_channels'
                               AND q.params->'_confirmed_private_roster_v1'='true'::jsonb))
                      AND (q.params->'account_ids') @> jsonb_build_array($2::bigint)
                    LIMIT $3
            ) picked ON TRUE
                WHERE a.id=$2 AND a.owner_id=$1""",
            owner_id, account_id, _MAX_ROWS + 1,
        ), timeout=_LOOKUP_TIMEOUT)
        if not rows:
            return UNCONFIRMED
        if any(_same_session_requested(row, account_id) for row in rows if row["op_type"]):
            return FOREGROUND
        if len(rows) > _MAX_ROWS:
            return UNCONFIRMED
    except Exception as exc:
        log.debug("daily foreground queue snapshot unconfirmed (%s)", type(exc).__name__)
        return UNCONFIRMED
    return None
