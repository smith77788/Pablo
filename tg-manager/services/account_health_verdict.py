"""Store a health observation only against the account and attempt it describes."""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime

from services import account_status as _status

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class VerdictWrite:
    outcome: str
    reactivated: bool = False


_SAVE = """
WITH attempt AS MATERIALIZED (
    SELECT id, params FROM operation_queue
     WHERE id=$1 AND owner_id=$2 AND claimed_by=$3 AND started_at=$4
       AND op_type='check_accounts_health' AND status='running'
       AND NOT COALESCE(pause_requested,false)
       AND NOT COALESCE(requires_approval,false)
       AND (scheduled_for IS NULL OR scheduled_for <= statement_timestamp())
     FOR UPDATE
), account AS MATERIALIZED (
    SELECT a.id, a.is_active,
           (a.is_active IS FALSE AND ($8::text='active' OR
               ($8::text='weak' AND NOT (COALESCE(a.acc_status,'active') = ANY($14::text[]))))) AS reactivate
      FROM attempt o JOIN tg_accounts a ON a.id=$5
     WHERE a.owner_id=$6 AND a.health_state_revision=$7
       AND a.op_lease_owner=$3 AND a.op_lease_until > clock_timestamp()
       AND NOT (COALESCE(o.params->'stopped_account_ids','[]'::jsonb) @> jsonb_build_array($5::bigint))
       AND NOT (COALESCE(o.params->'stopped_account_ids','[]'::jsonb) @> jsonb_build_array($5::bigint::text))
     FOR UPDATE OF a
), saved AS (
    UPDATE tg_accounts a SET
        is_active=CASE WHEN $8='auth' THEN FALSE WHEN p.reactivate THEN TRUE ELSE a.is_active END,
        acc_status=CASE WHEN p.reactivate THEN 'active' WHEN $8 IN ('auth','active','status') THEN $9 ELSE a.acc_status END,
        status_reason=CASE WHEN p.reactivate THEN NULL WHEN $8 IN ('auth','active','status') THEN $10 ELSE a.status_reason END,
        status_checked_at=CASE WHEN NOT p.reactivate AND $8 IN ('auth','active','status') THEN now() ELSE a.status_checked_at END,
        is_premium=CASE WHEN $11::bool THEN $12 ELSE a.is_premium END,
        has_photo=CASE WHEN $11::bool THEN $13 ELSE a.has_photo END,
        profile_checked_at=CASE WHEN $11::bool THEN now() ELSE a.profile_checked_at END
      FROM account p
     WHERE a.id=p.id AND (p.reactivate OR $8 IN ('auth','active','status') OR $11::bool)
     RETURNING p.reactivate AS reactivated
)
SELECT EXISTS(SELECT 1 FROM attempt) AS attempt_intact,
       EXISTS(SELECT 1 FROM account) AS account_intact,
       COALESCE((SELECT reactivated FROM saved),FALSE) AS reactivated
"""


async def persist(
    pool, *, op_id: int, requesting_owner: int, worker: str, claimed_at: datetime,
    account_id: int, account_owner: int, revision: int, mode: str, status: str,
    reason: str | None, profile: dict | None,
) -> VerdictWrite:
    """Single local round trip. Lock operation first, never across the remote probe."""
    if mode not in {"auth", "active", "weak", "status", "observe"}:
        raise ValueError("invalid health observation mode")
    row = await pool.fetchrow(
        _SAVE, op_id, requesting_owner, worker, claimed_at,
        account_id, account_owner, revision, mode, status, reason,
        profile is not None, bool(profile and profile.get("is_premium")),
        bool(profile and profile.get("has_photo")), sorted(_status.RESTRICTED_STATUSES),
        timeout=3.0,
    )
    if not row["attempt_intact"]:
        return VerdictWrite("attempt_lost")
    if not row["account_intact"]:
        return VerdictWrite("superseded")
    return VerdictWrite("current", reactivated=row["reactivated"])


# Use the same row lock for the journal and counter, so a successor cannot
# receive the record for this attempt. The account write was already ordered
# before any intervening cancellation; its database state is not rolled back.
RECORD_SQL = """
WITH attempt AS MATERIALIZED (
    SELECT id FROM operation_queue
     WHERE id=$1 AND owner_id=$2 AND claimed_by=$3 AND started_at=$4
       AND op_type='check_accounts_health' AND status='running'
       AND NOT COALESCE(pause_requested,false)
       AND NOT COALESCE(requires_approval,false)
       AND (scheduled_for IS NULL OR scheduled_for <= statement_timestamp())
     FOR UPDATE
), logged AS (
    INSERT INTO operation_log(op_id, step_num, target, status, message)
    SELECT id, $5, $6, $7, $8 FROM attempt RETURNING op_id
)
UPDATE operation_queue q SET done_items=COALESCE(q.done_items,0)+1
 FROM logged WHERE q.id=logged.op_id
"""


NO_DEFERRED_INTENT = (
    " AND NOT COALESCE(pause_requested,false) AND NOT COALESCE(requires_approval,false)"
    " AND (scheduled_for IS NULL OR scheduled_for <= statement_timestamp())"
)


async def settle_deferred_intent(pool, op_id: int, owner: int, worker: str, claimed_at: datetime) -> None:
    """Honor queued owner intent without writing an ordinary terminal result."""
    try:
        await pool.execute(
            """UPDATE operation_queue SET
                 status=CASE WHEN pause_requested THEN 'paused'
                             WHEN requires_approval THEN 'waiting_approval'
                             ELSE 'pending' END,
                 started_at=NULL, claimed_by=NULL, acct_wait_since=NULL
               WHERE id=$1 AND owner_id=$2 AND claimed_by=$3 AND started_at=$4
                 AND op_type='check_accounts_health' AND status='running'
                 AND (pause_requested OR requires_approval OR scheduled_for > statement_timestamp())""",
            op_id, owner, worker, claimed_at, timeout=3.0,
        )
    except Exception as exc:
        log.warning("check_accounts_health: deferred intent not confirmed (%s)", type(exc).__name__)
