"""Bounded opt-in alerts for fresh owner-scoped fleet inbox inserts.

No Telegram calls, message contents, peer identities or account IDs leave this
module. The caller supplies trusted owner authentication and the enqueue call
uses the same transaction as the new inbox row. A DB lease is not a send.
Workers must call authorize_claim immediately before their existing transport.
A revoke/quiet change committed before authorization suppresses delivery;
a transport already authorized/in flight cannot be recalled. No row lock is
held during transport, and unknown receipts/expired claims are never replayed.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
import logging
from typing import Literal
from uuid import UUID, uuid4

from services import quiet_hours

CAP = 100
BATCH_DELAY = timedelta(seconds=60)
MIN_GAP = timedelta(minutes=5)
RECHECK = timedelta(minutes=10)
LEASE = timedelta(seconds=30)
MAX_RETRIES = 2
FEED_KEY = "crm_inbound"
log = logging.getLogger(__name__)


@dataclass(frozen=True)
class AlertClaim:
    owner_id: int
    token: UUID
    count: int  # CAP means "at least CAP", not an exact overflow count.


@dataclass(frozen=True)
class AlertSetting:
    enabled: bool  # Explicit preference, never inferred from the legacy setting.
    effective: bool
    delivery_mode: Literal["batched", "digest"]
    quiet_enabled: bool


def _id(value: int) -> bool:
    return type(value) is int and 0 < value <= 2**63 - 1


def _enabled(row) -> bool:
    return bool(row and row["crm_inbound"] is True and row["leads"] is True)


def _quiet(row, now: datetime) -> bool:
    return bool(row["quiet_enabled"] and quiet_hours.in_quiet(
        now, row["quiet_start"], row["quiet_end"], row["tz"],
    ))


def _now(now: datetime | None) -> datetime:
    if now is None:
        return datetime.now(UTC)
    if now.utcoffset() is None:
        raise ValueError("aware UTC clock required")
    return now.astimezone(UTC)


async def get_setting(pool, *, owner_id: int, authenticated_actor_id: int) -> AlertSetting | None:
    """Read settings from the current authenticated owner, without creating a row.

    None means denied. An absent settings row means the owner never opted in.
    Effective excludes temporary holds: quiet/digest controls delay, not consent.
    Backend read failure propagates so the route can show unavailable, not off.
    """
    if not _id(owner_id) or not _id(authenticated_actor_id) or owner_id != authenticated_actor_id:
        return None
    row = await pool.fetchrow(
        """SELECT crm_inbound, leads, quiet_enabled, digest_only
           FROM notification_settings WHERE user_id=$1""", owner_id,
    )
    if row is None:
        return AlertSetting(False, False, "batched", False)
    return AlertSetting(
        row["crm_inbound"] is True, _enabled(row),
        "digest" if row["digest_only"] is True else "batched",
        row["quiet_enabled"] is True,
    )


async def set_enabled(pool, *, owner_id: int, authenticated_actor_id: int, enabled: bool) -> bool:
    """Set explicit CRM opt-in and synchronously clear pending/leased work on revoke."""
    if not _id(owner_id) or not _id(authenticated_actor_id) or owner_id != authenticated_actor_id:
        return False
    if type(enabled) is not bool:
        return False
    async with pool.acquire() as conn, conn.transaction():
        await conn.execute(
            """INSERT INTO notification_settings(user_id, crm_inbound) VALUES ($1, $2)
               ON CONFLICT (user_id) DO UPDATE SET crm_inbound = $2, updated_at = now()""",
            owner_id, enabled,
        )
        if not enabled:
            # Keep the cooldown history to prevent disable/re-enable bypass.
            await conn.execute(
                """UPDATE crm_inbound_alert_outbox SET pending_count=0, pending_attempts=0,
                       due_at=NULL, claim_token=NULL, claim_authorized=FALSE, claim_count=0, claim_attempts=0,
                       claim_expires_at=NULL WHERE owner_id=$1""", owner_id,
            )
    return True


async def enqueue(conn, *, owner_id: int, account_id: int, peer_user_id: int,
                  msg_id: int, now: datetime | None = None) -> bool:
    """Mark exact current-source inbox row once and batch if opted in.

    False includes replay, denial or disabled preferences; it is not a
    transport status. Passing a connection outside a transaction is rejected.
    """
    if not conn.is_in_transaction():
        raise ValueError("enqueue must share the inbox insert transaction")
    if not all(map(_id, (owner_id, account_id, peer_user_id, msg_id))):
        return False
    prefs = await conn.fetchrow(
        """SELECT crm_inbound, leads FROM notification_settings
           WHERE user_id=$1 FOR SHARE""", owner_id,
    )
    marked = await conn.fetchval(
        """UPDATE inbox_messages m SET crm_inbound_alert_processed=TRUE
           FROM tg_accounts a
           WHERE m.owner_id=$1 AND m.account_id=$2 AND m.peer_user_id=$3 AND m.msg_id=$4
             AND a.id=m.account_id AND a.owner_id=m.owner_id AND a.is_active IS TRUE
             AND COALESCE(a.acc_status,'active')='active' AND NOT m.crm_inbound_alert_processed
           RETURNING m.id""", owner_id, account_id, peer_user_id, msg_id,
    )
    if not marked or not _enabled(prefs):
        return False
    due = _now(now) + BATCH_DELAY
    await conn.execute(
        """INSERT INTO crm_inbound_alert_outbox(owner_id, pending_count, due_at)
           VALUES ($1, 1, $2)
           ON CONFLICT (owner_id) DO UPDATE SET
               pending_count = LEAST(crm_inbound_alert_outbox.pending_count + 1, $3),
               due_at = COALESCE(crm_inbound_alert_outbox.due_at, EXCLUDED.due_at)""",
        owner_id, due, CAP,
    )
    # One silent Inbox marker per owner. Only genuine ingress can refresh
    # it; send attempts, retries and receipts don't change read state.
    # A missing feed during rollout must not take down the existing outbox.
    try:
        async with conn.transaction():
            await conn.execute("""
                INSERT INTO notification_feed
                    (owner_id, pref, text, link, live_key, updated_at)
                VALUES ($1, 'leads', 'Новые входящие в CRM',
                        '{"fn":"openInbox","arg":"inbox"}'::jsonb, $2, now())
                ON CONFLICT (owner_id, live_key) WHERE live_key IS NOT NULL
                DO UPDATE SET text=EXCLUDED.text, link=EXCLUDED.link,
                    created_at=now(), updated_at=now(), read_at=NULL
            """, owner_id, FEED_KEY, timeout=0.5)
    except Exception as exc:
        log.warning("CRM inbound feed unavailable (%s)", type(exc).__name__)
    return True


async def claim_due(pool, *, now: datetime | None = None) -> AlertClaim | None:
    """Claim at most one bounded owner batch, no network, no transaction escapes."""
    t = _now(now)
    async with pool.acquire() as conn, conn.transaction():
        row = await conn.fetchrow(
            """SELECT o.*, p.crm_inbound, p.leads, p.quiet_enabled, p.quiet_start,
                      p.quiet_end, p.tz, p.digest_only, p.digest_hour
               FROM crm_inbound_alert_outbox o LEFT JOIN notification_settings p
                 ON p.user_id=o.owner_id
               WHERE o.pending_count>0 AND o.due_at <= $1
                 AND (o.claim_token IS NULL OR o.claim_expires_at <= $1)
               ORDER BY o.due_at, o.owner_id LIMIT 1 FOR UPDATE OF o SKIP LOCKED""", t,
        )
        if not row:
            return None
        owner = row["owner_id"]
        if not _enabled(row):
            await conn.execute(
                """UPDATE crm_inbound_alert_outbox SET pending_count=0, pending_attempts=0,
                       due_at=NULL, claim_token=NULL, claim_authorized=FALSE, claim_count=0, claim_attempts=0,
                       claim_expires_at=NULL WHERE owner_id=$1""", owner,
            )
            return None
        last = row["last_claim_at"]
        if _quiet(row, t) or (row["digest_only"] and not quiet_hours.digest_due(
            t, row["digest_hour"], last, row["tz"],
        )):
            await conn.execute(
                "UPDATE crm_inbound_alert_outbox SET due_at=$2 WHERE owner_id=$1", owner, t + RECHECK,
            )
            return None
        if last and t < last + MIN_GAP:
            await conn.execute(
                "UPDATE crm_inbound_alert_outbox SET due_at=$2 WHERE owner_id=$1", owner, last + MIN_GAP,
            )
            return None
        token = uuid4()
        await conn.execute(
            """UPDATE crm_inbound_alert_outbox
               SET claim_token=$2, claim_authorized=FALSE, claim_count=pending_count, claim_attempts=pending_attempts,
                   claim_expires_at=$3, last_claim_at=$4, pending_count=0, pending_attempts=0,
                   due_at=NULL WHERE owner_id=$1""", owner, token, t + LEASE, t,
        )
        return AlertClaim(owner, token, row["pending_count"])


async def authorize_claim(pool, claim: AlertClaim, *, now: datetime | None = None) -> bool:
    """Consume one permission to start the transport, never authorize a replay."""
    t = _now(now)
    async with pool.acquire() as conn, conn.transaction():
        # Same policy→outbox lock order as set_enabled/enqueue, lock released
        # before the caller is allowed to invoke external transport.
        row = await conn.fetchrow(
            """SELECT crm_inbound, leads, quiet_enabled, quiet_start, quiet_end,
                      tz, digest_only, digest_hour
               FROM notification_settings WHERE user_id=$1 FOR SHARE""", claim.owner_id,
        )
        if not _enabled(row) or _quiet(row, t):
            return False
        if row["digest_only"] and not quiet_hours.digest_due(
            t, row["digest_hour"], None, row["tz"],
        ):
            return False
        status = await conn.execute(
            """UPDATE crm_inbound_alert_outbox SET claim_authorized=TRUE
               WHERE owner_id=$1 AND claim_token=$2 AND claim_count=$3
                 AND claim_expires_at > $4 AND NOT claim_authorized""",
            claim.owner_id, claim.token, claim.count, t,
        )
        return status == "UPDATE 1"


async def finish(
    pool, claim: AlertClaim, *, outcome: Literal["delivered", "not_sent", "unknown"],
    now: datetime | None = None,
) -> bool:
    """Close one claim. Only definite non-send permits capped retry."""
    if outcome not in ("delivered", "not_sent", "unknown"):
        raise ValueError("invalid alert receipt")
    t = _now(now)
    status = await pool.execute(
        """UPDATE crm_inbound_alert_outbox SET
               pending_count=CASE WHEN $3 AND claim_attempts < $4
                   THEN LEAST($5, pending_count + claim_count) ELSE pending_count END,
               pending_attempts=CASE WHEN $3 AND claim_attempts < $4
                   THEN GREATEST(pending_attempts, claim_attempts + 1) ELSE pending_attempts END,
               due_at=CASE WHEN $3 AND claim_attempts < $4
                   THEN GREATEST(COALESCE(due_at, $6), $6) ELSE due_at END,
               claim_token=NULL, claim_authorized=FALSE, claim_count=0, claim_attempts=0, claim_expires_at=NULL
           WHERE owner_id=$1 AND claim_token=$2 AND claim_count=$7
             AND claim_expires_at > $8 AND (NOT $9 OR claim_authorized)""",
        claim.owner_id, claim.token, outcome == "not_sent", MAX_RETRIES, CAP, t + MIN_GAP,
        claim.count, t, outcome == "delivered",
    )
    return status == "UPDATE 1"
