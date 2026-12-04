"""Single-canary observation; returns evidence, not permission to perform a write."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone

from services import channel_description_probe, channel_description_probe_scope

_HOLD_SECONDS = 15
_MAX_RETRY = 2**31 - 1
_STATUSES = {"verified", "denied", "unknown", "rate_limited"}


class ProbeScopeUnavailable(Exception):
    """Missing and unauthorized plans or bots are indistinguishable."""


def _response(status, reason, *, comparison=None, checked_at=None, retry_after=None):
    return {"status": status, "reason": reason, "comparison": comparison, "checked_at": checked_at,
            "retry_after": retry_after, "telegram_changed": False}


async def inspect_canary(pool, owner_id: int, plan_id, bot_id: int) -> dict:
    bound = await channel_description_probe_scope.resolve(pool, owner_id, plan_id, bot_id)
    if not bound:
        raise ProbeScopeUnavailable
    won = await pool.fetchval(
        """INSERT INTO channel_description_probe_budget(owner_id,bot_id,blocked_until)
           VALUES($1,$2,clock_timestamp()+make_interval(secs => $3::int))
           ON CONFLICT(owner_id,bot_id) DO UPDATE SET blocked_until=EXCLUDED.blocked_until
           WHERE channel_description_probe_budget.blocked_until<=clock_timestamp()
           RETURNING 1""", owner_id, bot_id, _HOLD_SECONDS,
    )
    if not won:
        remaining = await pool.fetchval(
            """SELECT ceil(extract(epoch FROM blocked_until-clock_timestamp()))::bigint
               FROM channel_description_probe_budget WHERE owner_id=$1 AND bot_id=$2""",
            owner_id, bot_id,
        )
        return _response("rate_limited", "local_cooldown", retry_after=max(1, int(remaining or 1)))

    try:
        result = await asyncio.wait_for(
            channel_description_probe.probe(bound["token"], bot_id, bound["channel_id"]), timeout=12,
        )
    except Exception:
        # Never log exceptions containing Bot API request URLs or credentials.
        return _response("unknown", "probe_unavailable")
    if not isinstance(result, dict) or result.get("status") not in _STATUSES:
        return _response("unknown", "probe_unavailable")
    status = result["status"]
    if status == "rate_limited":
        retry = result.get("retry_after")
        retry = min(retry, _MAX_RETRY) if type(retry) is int and retry > 0 else _HOLD_SECONDS
        await pool.execute(
            """UPDATE channel_description_probe_budget
               SET blocked_until=greatest(blocked_until,clock_timestamp()+make_interval(secs => $3::int))
               WHERE owner_id=$1 AND bot_id=$2""", owner_id, bot_id, retry,
        )
        return _response(status, "telegram_cooldown", retry_after=retry)

    # An observation must not become a positive answer for a changed local plan,
    # replaced bot/credential, or a channel whose binding was revoked mid-read.
    current = await channel_description_probe_scope.resolve(pool, owner_id, plan_id, bot_id)
    if current != bound:
        return _response("unknown", "scope_changed")
    if status == "verified":
        about = result.get("description")
        if not isinstance(about, str):
            return _response("unknown", "probe_unavailable")
        comparison = "same" if about == bound["desired"] else "different"
        return _response(status, "right_confirmed", comparison=comparison,
                         checked_at=datetime.now(timezone.utc).isoformat())
    if status == "denied":
        return _response(status, "right_not_confirmed")
    return _response("unknown", "probe_unavailable")
