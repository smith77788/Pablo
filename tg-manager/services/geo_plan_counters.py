"""Exact-owner, whole-plan Geo ledger counters; not an attempt receipt.

This is a bounded-wait local SQL snapshot. Asset IDs corroborate stored creation
or attachment outcomes only; they are neither returned nor rechecked remotely.
A count is not authorization to create, retry, or recover any target.
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import asdict, dataclass, field
from datetime import UTC
from typing import Literal

from aiohttp import web

from services.geo_existing_channels import EXISTING_ROLE

PATH = "/api/miniapp/global_presence/{plan_id}/counters"
OPERATION_PATH = "/api/miniapp/operation/{op_id}/geo_counters"
_READ_TIMEOUT = 3
log = logging.getLogger(__name__)

_SELECT = """
SELECT snapshot.*, statement_timestamp() AS observed_at
FROM global_presence_plans p
CROSS JOIN LATERAL (
    SELECT count(*) AS total,
           count(*) FILTER (WHERE bucket='created_confirmed') AS created_confirmed,
           count(*) FILTER (WHERE bucket='existing_confirmed') AS existing_confirmed,
           count(*) FILTER (WHERE bucket='failed') AS failed,
           count(*) FILTER (WHERE bucket='pending') AS pending,
           count(*) FILTER (WHERE bucket='in_progress') AS in_progress,
           count(*) FILTER (WHERE bucket='cancelled') AS cancelled,
           count(*) FILTER (WHERE bucket IN ('done_no_asset','pending_with_asset','unrecognized')) AS unresolved,
           count(*) FILTER (WHERE bucket='done_no_asset') AS done_no_asset,
           count(*) FILTER (WHERE bucket='pending_with_asset') AS pending_with_asset,
           count(*) FILTER (WHERE bucket='unrecognized') AS unrecognized,
           count(*) FILTER (WHERE status IN ('done','failed')) AS ledger_done_or_failed,
           count(*) FILTER (WHERE bucket='failed' AND has_asset) AS failed_with_asset,
           count(*) FILTER (WHERE bucket='failed' AND retryable IS FALSE) AS failed_retry_blocked,
           count(*) FILTER (WHERE bucket='in_progress' AND has_asset) AS in_progress_with_asset
    FROM (
        SELECT status, retryable, (result_asset_id IS NOT NULL AND result_asset_id<>0) AS has_asset,
               CASE
                   WHEN status='done' AND COALESCE(result_asset_id,0)=0 THEN 'done_no_asset'
                   WHEN status='done' AND role=$3 THEN 'existing_confirmed'
                   WHEN status='done' THEN 'created_confirmed'
                   WHEN status='failed' THEN 'failed'
                   WHEN status='pending' AND COALESCE(result_asset_id,0)<>0 THEN 'pending_with_asset'
                   WHEN status='pending' THEN 'pending'
                   WHEN status='running' THEN 'in_progress'
                   WHEN status='cancelled' THEN 'cancelled'
                   ELSE 'unrecognized'
               END AS bucket
        FROM global_presence_targets t WHERE t.plan_id=p.id
    ) local_targets
) snapshot
"""
_QUERY = _SELECT + "WHERE p.id=$1 AND p.owner_id=$2"
_OPERATION_QUERY = _SELECT + """
WHERE p.owner_id=$2 AND p.id=(
    SELECT CASE WHEN (q.params->>'plan_id') ~ '^[1-9][0-9]{0,9}$'
                THEN CASE WHEN (q.params->>'plan_id')::bigint < 2147483648
                          THEN (q.params->>'plan_id')::integer END
                END
    FROM operation_queue q
    WHERE q.id=$1 AND q.owner_id=$2 AND q.op_type=ANY($4::text[])
)
"""

_PARTITIONS = (
    "created_confirmed", "existing_confirmed", "failed", "pending", "in_progress", "cancelled", "unresolved",
)
_NO_REMOTE_EVIDENCE = (
    "These are whole-plan ledger statuses. Confirmed means a matching local target status "
    "and asset receipt, not current readability in Telegram."
)
_NO_ATTEMPT_EVIDENCE = (
    "Current plan state cannot reconstruct a launch attempt, submitted count, or authorized target set."
)


@dataclass(frozen=True)
class AttemptScope:
    state: Literal["not_observed"] = "not_observed"
    submitted_count: None = None
    note: str = _NO_ATTEMPT_EVIDENCE


@dataclass(frozen=True)
class GeoPlanCounters:
    total: int
    partitions: dict[str, int]
    unresolved_reasons: dict[str, int]
    ledger_done_or_failed: int
    failed_with_asset: int
    failed_retry_blocked: int
    in_progress_with_asset: int
    observed_at: str
    scope: Literal["whole_plan"] = "whole_plan"
    attempt: AttemptScope = field(default_factory=AttemptScope)
    remote_verified: bool = False
    note: str = _NO_REMOTE_EVIDENCE


def _owner(value) -> bool:
    return type(value) is int and 0 < value < 2**63


def _serial_id(value) -> bool:
    # Plan and queue serial IDs are PostgreSQL int32, not Telegram chat IDs.
    return type(value) is int and 0 < value < 2**31


async def read_geo_plan_counters(
    pool, *, owner_id: int, authenticated_actor_id: int, plan_id: int,
) -> GeoPlanCounters | None:
    """Read one whole-plan aggregate; None for missing/foreign plan or wrong actor.

    Missing/foreign plans and an owned empty plan are distinguishable. Database
    failures propagate, so a caller never presents a failed lookup as zero.
    """
    if not (_owner(owner_id) and _owner(authenticated_actor_id)
            and owner_id == authenticated_actor_id and _serial_id(plan_id)):
        return None
    return await _read_counters(pool, _QUERY, plan_id, owner_id, EXISTING_ROLE)


async def read_geo_operation_counters(
    pool, *, owner_id: int, authenticated_actor_id: int, op_id: int,
) -> GeoPlanCounters | None:
    """Resolve the current linked plan under exact owned operation and plan scope.

    Does not inspect secrets, decode a user-supplied link or reconstruct an
    attempt. Missing, invalid and foreign operation/plan links look identical.
    """
    if not (_owner(owner_id) and _owner(authenticated_actor_id)
            and owner_id == authenticated_actor_id and _serial_id(op_id)):
        return None
    from services.operation_bus import _PRESENCE_CREATION_TYPES

    return await _read_counters(
        pool, _OPERATION_QUERY, op_id, owner_id, EXISTING_ROLE, list(_PRESENCE_CREATION_TYPES),
    )


async def _read_counters(pool, sql, *args) -> GeoPlanCounters | None:
    async with asyncio.timeout(_READ_TIMEOUT):
        row = await pool.fetchrow(sql, *args)
    if row is None:
        return None
    return GeoPlanCounters(
        row["total"], {name: row[name] for name in _PARTITIONS},
        {reason: row[reason] for reason in ("done_no_asset", "pending_with_asset", "unrecognized")},
        row["ledger_done_or_failed"], row["failed_with_asset"],
        row["failed_retry_blocked"], row["in_progress_with_asset"],
        row["observed_at"].astimezone(UTC).isoformat().replace("+00:00", "Z"),
    )


def _make_get(pool, *, resource: str, reader):
    def reply(body, status=200):
        return web.json_response(body, status=status, headers={"Cache-Control": "no-store"})

    async def get(request: web.Request) -> web.Response:
        from services.mini_app_api import _get_uid

        auth = request.headers.getall("Authorization", [])
        if len(auth) != 1 or not auth[0].startswith("Bearer ") or not auth[0][7:].strip():
            return reply({"ok": False, "error": "unauthorized"}, 401)
        owner = _get_uid(request)
        if not _owner(owner):
            return reply({"ok": False, "error": "unauthorized"}, 401)
        raw = request.match_info.get(resource) or ""
        if (
            request.query_string or request.can_read_body or not raw.isascii()
            or not raw.isdecimal() or len(raw) > 10 or not _serial_id(int(raw))
        ):
            return reply({"ok": False, "error": "invalid_counters_request"}, 400)
        try:
            value = await reader(
                pool, owner_id=owner, authenticated_actor_id=owner, **{resource: int(raw)},
            )
            if value is None:
                return reply({"ok": False, "error": "plan_not_found"}, 404)
            return reply({"ok": True, "version": 1, "counters": asdict(value)})
        except Exception as exc:
            log.warning("Geo plan counters unavailable (%s)", type(exc).__name__)
            return reply({"ok": False, "error": "counters_unavailable"}, 503)

    return get



def make_handler(pool):
    """Optional plan-ID detail subroute; not mounted by setup_operation_route."""
    return _make_get(pool, resource="plan_id", reader=read_geo_plan_counters)


def setup_operation_route(app: web.Application, pool) -> None:
    """Mount explicitly opened Geo operation counters; no polling hooks."""
    get = _make_get(pool, resource="op_id", reader=read_geo_operation_counters)
    app.router.add_get(OPERATION_PATH, get, allow_head=False)
