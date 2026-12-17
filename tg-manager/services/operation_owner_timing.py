"""Read-only owner timing report for one bounded creation-window sample.

The latest sample may be truncated. Windows page by caller-provided UTC time
boundaries, not encoded internal operation IDs. Current mutable receipt state
is reported as observed at as_of, not reconstructed as of the window end.
"""
from __future__ import annotations

import asyncio
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from asyncpg import Connection, UndefinedColumnError
from asyncpg.pool import PoolConnectionProxy

from services.operation_timing_inventory import PhaseSummary, ReceiptTiming, TimingInventory, build_inventory

MAX_WINDOW = timedelta(days=31)
MAX_SAMPLE = 1000
DEFAULT_SAMPLE = 250
MIN_RANK_OBSERVATIONS = 5
_READ_TIMEOUT = 3

# ID is an internal deterministic tie-breaker, never selected or returned.
# Only a coarse eligibility/exclusion code leaves the DB for retry/approval fields.
_QUERY = """
SELECT op_type, status, created_at, scheduled_for, started_at, finished_at, total_items,
       cancel_receipt_confirmed_at,
       CASE
           WHEN scheduled_for IS NOT NULL OR status='scheduled' THEN 'scheduled'
           WHEN requires_approval IS TRUE OR approved_at IS NOT NULL OR status='waiting_approval' THEN 'approval'
           WHEN pause_requested IS TRUE OR status='paused' THEN 'paused'
           WHEN requires_approval IS NULL THEN 'approval_metadata_ambiguous'
           WHEN params ? 'retry_of_op' THEN 'retry_or_revive'
           WHEN retry_count IS NULL OR retry_count < 0 OR revive_count IS NULL OR revive_count < 0
                OR revive_total IS NULL OR revive_total < 0 OR revive_mark IS NULL
                OR revive_mark < 0 THEN 'retry_metadata_ambiguous'
           WHEN retry_count > 0 OR revive_count > 0 OR revive_total > 0
                OR revive_mark > 0 THEN 'retry_or_revive'
           WHEN status IS NULL OR status NOT IN ('pending','running','done','partial','failed','cancelled')
                THEN 'unknown_state'
           ELSE 'candidate'
       END AS queue_scope
FROM operation_queue
WHERE owner_id=$1 AND created_at >= $2 AND created_at < $3
ORDER BY created_at DESC, id DESC
LIMIT $4
"""
_PRE_RECEIPT_QUERY = _QUERY.replace(
    "       cancel_receipt_confirmed_at,",
    "       NULL::timestamptz AS cancel_receipt_confirmed_at,",
)
_QUEUE_EXCLUSIONS = frozenset({
    "scheduled", "approval", "approval_metadata_ambiguous", "paused",
    "retry_metadata_ambiguous", "retry_or_revive", "unknown_state",
})
_SIZE_KEYS = ("single_or_empty", "2_to_20", "21_to_100", "101_plus", "unknown")


@dataclass(frozen=True)
class QueueTypeSample:
    op_type: str
    sample_count: int
    size_buckets: dict[str, int]
    excluded: dict[str, int]
    unscheduled_claim_proxy: PhaseSummary


@dataclass(frozen=True)
class OwnerTimingReport:
    window_start: datetime
    window_end: datetime
    preceding_window_end: datetime
    sample_limit: int
    window_truncated: bool
    inventory: TimingInventory
    queue_by_type: tuple[QueueTypeSample, ...]
    queue_ranked_types: tuple[str, ...]
    ranking_min_observed: int
    queue_note: str


@dataclass(frozen=True)
class _OwnerTimingSample:
    start: datetime
    end: datetime
    as_of: datetime
    limit: int
    rows: list


def _id(value) -> bool:
    return type(value) is int and 0 < value < 2**63


def _aware(value) -> datetime:
    try:
        if isinstance(value, datetime) and value.utcoffset() is not None:
            return value.astimezone(UTC)
    except (ValueError, OverflowError, TypeError):
        pass
    raise ValueError("timezone-aware window and observation timestamps required")


def _size(value) -> str:
    if type(value) is not int or value < 0:
        return "unknown"
    if value <= 1:
        return "single_or_empty"
    if value <= 20:
        return "2_to_20"
    if value <= 100:
        return "21_to_100"
    return "101_plus"


def _project(rows, *, start: datetime, end: datetime, as_of: datetime, limit: int) -> OwnerTimingReport:
    receipts = [ReceiptTiming.from_metadata(row) for row in rows[:limit + 1]]
    inventory = build_inventory(receipts, as_of=as_of, limit=limit)
    kinds = [d.op_type for d in inventory.operation_types]
    known = set(kinds)
    sizes: dict[str, Counter[str]] = {kind: Counter() for kind in kinds}
    exclusions: dict[str, Counter[str]] = {kind: Counter() for kind in kinds}
    candidates = []
    for row, receipt in zip(rows[:limit], receipts[:limit]):
        if receipt.op_type not in known:
            continue
        sizes[receipt.op_type][_size(row["total_items"])] += 1
        marker = row["queue_scope"]
        if marker == "candidate":
            candidates.append(receipt)
        else:
            reason = marker if marker in _QUEUE_EXCLUSIONS else "queue_metadata_ambiguous"
            exclusions[receipt.op_type][reason] += 1
    eligible = build_inventory(candidates, as_of=as_of, registered_types=kinds, limit=limit)
    lookup = {x.op_type: x.phases["enqueue_to_claim"] for x in eligible.operation_types}
    queue = tuple(QueueTypeSample(
        d.op_type, d.samples, {key: sizes[d.op_type][key] for key in _SIZE_KEYS},
        dict(sorted(exclusions[d.op_type].items())), lookup[d.op_type],
    ) for d in inventory.operation_types)
    ranked = sorted(
        (item for item in queue if item.unscheduled_claim_proxy.observed >= MIN_RANK_OBSERVATIONS),
        key=lambda item: (-(item.unscheduled_claim_proxy.p95_ms or 0), item.op_type),
    )
    return OwnerTimingReport(
        start, end, start, limit, inventory.sampled_prefix_truncated,
        inventory, queue, tuple(item.op_type for item in ranked), MIN_RANK_OBSERVATIONS,
        "Unscheduled claim proxy excludes recorded schedules, approvals, pauses, known retries and "
        "ambiguous retry metadata. Historical eligibility/retry state may have been rewritten: "
        "this is not exact queue readiness, active worker time or Telegram latency. "
        "If truncated, use a narrower creation window; no row-level history is exposed.",
    )


async def _read_owner_sample(
    pool, *, owner_id: int, authenticated_actor_id: int,
    window_start: datetime, window_end: datetime, limit: int = DEFAULT_SAMPLE,
    as_of: datetime | None = None,
) -> _OwnerTimingSample | None:
    """Check owner; read at most limit+1 private receipt metadata rows, no writes.

    None means denied without database access. DB errors/timeouts propagate so
    the caller cannot mistake an inaccessible window for an empty report.
    """
    if not _id(owner_id) or not _id(authenticated_actor_id) or authenticated_actor_id != owner_id:
        return None
    start, end = _aware(window_start), _aware(window_end)
    observed_at = datetime.now(UTC) if as_of is None else _aware(as_of)
    if not start < end <= observed_at or end - start > MAX_WINDOW:
        raise ValueError("window must be nonempty, at most 31 days and end by the observation cutoff")
    if type(limit) is not int or not 1 <= limit <= MAX_SAMPLE:
        raise ValueError("invalid owner timing sample size")
    async def fetch(query):
        if isinstance(pool, (Connection, PoolConnectionProxy)) and pool.is_in_transaction():
            # UndefinedColumn aborts the current PostgreSQL transaction. A
            # nested transaction is a savepoint, so the old schema query can
            # run without discarding the caller's transaction or snapshot.
            async with pool.transaction():
                return await pool.fetch(query, owner_id, start, end, limit + 1)
        return await pool.fetch(query, owner_id, start, end, limit + 1)

    async with asyncio.timeout(_READ_TIMEOUT):
        try:
            rows = await fetch(_QUERY)
        except UndefinedColumnError:
            # A new API process may briefly serve with the preceding schema.
            # Only this field becomes unavailable; unrelated failures still surface.
            rows = await fetch(_PRE_RECEIPT_QUERY)
    return _OwnerTimingSample(start, end, observed_at, limit, rows)



async def read_owner_timing(
    pool, *, owner_id: int, authenticated_actor_id: int,
    window_start: datetime, window_end: datetime, limit: int = DEFAULT_SAMPLE,
    as_of: datetime | None = None,
) -> OwnerTimingReport | None:
    """Build the internal type report from the same guarded metadata snapshot."""
    sample = await _read_owner_sample(
        pool, owner_id=owner_id, authenticated_actor_id=authenticated_actor_id,
        window_start=window_start, window_end=window_end, limit=limit, as_of=as_of,
    )
    if sample is None:
        return None
    return _project(
        sample.rows, start=sample.start, end=sample.end, as_of=sample.as_of, limit=sample.limit,
    )
