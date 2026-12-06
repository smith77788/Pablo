"""Settle periodic monitor evidence against the exact admitted account snapshot."""
from __future__ import annotations

import logging
from dataclasses import dataclass, replace

import asyncpg

from services.account_status import DEAD_STATUSES, RESTRICTED_STATUSES

log = logging.getLogger(__name__)

@dataclass(frozen=True)
class Settlement:
    old_status: str
    status: str
    conflict: str | None
    changed: bool
    observed: bool
    confirmed_revision: int | None = None


_OBSERVED_STATES = DEAD_STATUSES | {"active", "cooldown"}
_CURRENT = """
    a.id = $1 AND a.owner_id = $2 AND a.is_active IS TRUE
    AND a.health_state_revision = $3 AND a.session_str IS NOT NULL
    AND a.cf_relay_url IS NOT DISTINCT FROM $4::text
    AND (SELECT p.proxy_url FROM user_proxies p
         WHERE p.id = a.proxy_id AND p.is_active IS TRUE)
         IS NOT DISTINCT FROM $5::text
    AND a.session_conflict_at IS NOT DISTINCT FROM $6::timestamptz
    AND a.op_lease_owner = $7 AND a.op_lease_until > clock_timestamp()
"""
_IS_CURRENT = "SELECT EXISTS (SELECT 1 FROM tg_accounts a WHERE " + _CURRENT + ")"
_APPLY = """
    UPDATE tg_accounts a
       SET acc_status = CASE WHEN $8 THEN $9 ELSE a.acc_status END,
           status_reason = CASE WHEN $8 THEN $10 ELSE a.status_reason END,
           session_conflict_at = CASE
               WHEN $11 THEN clock_timestamp() WHEN $12 THEN NULL
               ELSE a.session_conflict_at END
     WHERE """ + _CURRENT + " RETURNING a.health_state_revision"
_ENRICH_EVENT = """
    UPDATE account_status_events
       SET reason = COALESCE($3, reason), source = 'session_health'
     WHERE id = (
           SELECT id FROM account_status_events
            WHERE acc_id = $1 AND owner_id = $2 AND new_status = $4
              AND processed_at IS NULL
            ORDER BY id DESC LIMIT 1)
"""


def classify(acc, result) -> Settlement:
    """Interpret only provider evidence, not missing/ambiguous observations."""
    previous = acc.get("acc_status") or "active"
    status = result.get("status")
    if (result.get("session_busy") is True or not isinstance(status, str)
            or status not in _OBSERVED_STATES):
        return Settlement(previous, previous, None, False, False)
    if result.get("session_conflict") is True:
        if acc.get("session_conflict_at") is None:
            return Settlement(previous, previous, "first", False, True)
        return Settlement(previous, "cooldown", "repeated", previous != "cooldown", True)
    if (status == "active" and result.get("restriction_checked") is False
            and str(previous).strip().lower() in RESTRICTED_STATUSES):
        status = previous
    return Settlement(previous, status, None, status != previous, True)


def _args(acc, worker_id):
    return (acc["id"], acc["owner_id"], acc["health_state_revision"],
            acc["cf_relay_url"], acc["proxy_url"], acc.get("session_conflict_at"), worker_id)


async def is_current(pool, acc, *, worker_id) -> bool:
    """Refuse use on a missing, expired, replaced or unconfirmed snapshot."""
    try:
        return bool(await pool.fetchval(_IS_CURRENT, *_args(acc, worker_id), timeout=0.5))
    except (asyncpg.PostgresError, asyncpg.InterfaceError, OSError, RuntimeError, KeyError, TypeError):
        return False


async def settle(pool, acc, *, worker_id, result) -> Settlement | None:
    """Compare-and-set the verdict and its trigger event in one transaction."""
    decision = classify(acc, result)
    clear = (decision.observed and decision.conflict is None
             and result.get("status") == "active" and acc.get("session_conflict_at") is not None)
    if not (decision.changed or decision.conflict or clear):
        if not await is_current(pool, acc, worker_id=worker_id):
            return None
        return replace(decision, confirmed_revision=acc["health_state_revision"])

    reason = str(result.get("reason") or "")
    confirmed = None
    try:
        async with pool.acquire(timeout=0.5) as conn:
            async with conn.transaction():
                # The UPDATE itself checks and locks the row. Event enrichment
                # sees the completed trigger insert while that row is locked.
                revision = await conn.fetchval(
                    _APPLY, *_args(acc, worker_id), decision.changed, decision.status,
                    reason, decision.conflict is not None, clear, timeout=0.5,
                )
                if revision is None:
                    return None
                if decision.changed:
                    await conn.execute(
                        _ENRICH_EVENT, acc["id"], acc["owner_id"], reason[:200] or None,
                        decision.status, timeout=0.5,
                    )
            confirmed = replace(decision, confirmed_revision=revision)
    except (asyncpg.PostgresError, asyncpg.InterfaceError, OSError, RuntimeError, KeyError, TypeError) as exc:
        # A missing COMMIT acknowledgment is not a verdict. If the transaction
        # was acknowledged, a later connection reset cannot undo that result.
        log.debug("session monitor verdict: persistence not acknowledged (%s)", type(exc).__name__)
        return confirmed
    return confirmed
