"""Internal timing inventory over sanitized operation receipt metadata.

No DB, job, transport or UI integration. Stored timestamps describe receipt
edges, not execution inside Telegram. Requeues can overwrite started_at and
scheduled_for; an observed start is not guaranteed to be the first attempt.
"""
from __future__ import annotations

from collections import Counter
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from itertools import islice

from services import op_status

MAX_SAMPLE = 5000
MS = timedelta(milliseconds=1)

# This is the entire receipt projection. Nothing needs result, params, labels,
# account/owner/target identifiers, or operation_audit payloads and durations.
METADATA_COLUMNS = (
    "op_type", "status", "created_at", "scheduled_for", "started_at", "finished_at",
    "cancel_receipt_confirmed_at",
)

PHASE_NOTES = {
    "enqueue_to_claim": "Creation to recorded claim; includes scheduling, approvals or retries.",
    "recorded_schedule_to_claim": "Stored scheduled_for to recorded claim, not a complete readiness history.",
    "claim_to_terminal": "Recorded claim to terminal receipt, not active worker or Telegram time.",
    "enqueue_to_terminal": "Creation to terminal receipt including waiting; cancellations have separate phases.",
    "enqueue_to_recorded_cancellation": "Creation to recorded cancellation, which might precede the actual stop.",
    "enqueue_to_cancel_receipt": "Creation to the database timestamp of the written cancellation receipt.",
    "cancel_marker_to_receipt": "Recorded cancellation to the cancellation receipt write; not Telegram stop time.",
    "active_handler": "Handler-entry and handler-exit timestamps are not in this receipt.",
    "telegram": "Telegram call timing is not in this receipt.",
    "terminal_persistence": "Handler-exit to terminal commit is not independently recorded in this receipt.",
}

_DISTINCT_GAPS = {
    "active_handler": "handler_edges_not_recorded",
    "telegram": "telegram_edges_not_recorded",
    "terminal_persistence": "terminal_commit_latency_not_recorded",
}


@dataclass(frozen=True)
class ReceiptTiming:
    op_type: str
    status: str
    created_at: datetime | None
    scheduled_for: datetime | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    cancel_receipt_confirmed_at: datetime | None = None

    @classmethod
    def from_metadata(cls, metadata: Mapping) -> ReceiptTiming:
        """Copy only the allowed metadata columns from a caller-provided row."""
        return cls(**{key: metadata.get(key) for key in METADATA_COLUMNS})


@dataclass(frozen=True)
class PhaseSummary:
    observed: int
    unobserved: int
    reasons: dict[str, int]
    p50_ms: int | None
    p95_ms: int | None
    min_ms: int | None
    max_ms: int | None


@dataclass(frozen=True)
class TypeSummary:
    op_type: str
    samples: int
    phases: dict[str, PhaseSummary]


@dataclass(frozen=True)
class TimingInventory:
    operation_types: tuple[TypeSummary, ...]
    inspected_rows: int
    unregistered_or_invalid_rows: int
    sampled_prefix_truncated: bool
    as_of: datetime
    phase_notes: dict[str, str]


class _Phase:
    def __init__(self):
        self.values: list[int] = []
        self.reasons: Counter[str] = Counter()

    def add(self, value: int | str) -> None:
        if isinstance(value, str):
            self.reasons[value] += 1
        else:
            self.values.append(value)

    def freeze(self) -> PhaseSummary:
        values = sorted(self.values)
        n = len(values)
        return PhaseSummary(
            observed=n,
            unobserved=sum(self.reasons.values()),
            reasons=dict(sorted(self.reasons.items())),
            p50_ms=values[(n * 50 + 99) // 100 - 1] if n else None,
            p95_ms=values[(n * 95 + 99) // 100 - 1] if n else None,
            min_ms=values[0] if n else None,
            max_ms=values[-1] if n else None,
        )


def _utc(value) -> datetime | None:
    try:
        if isinstance(value, datetime) and value.utcoffset() is not None:
            return value.astimezone(UTC)
    except (ValueError, OverflowError, TypeError):
        pass
    return None


def _edge(label: str, value, as_of: datetime) -> datetime | str:
    if value is None:
        return f"{label}_not_recorded"
    when = _utc(value)
    if when is None:
        return f"{label}_invalid"
    if when > as_of:
        return f"{label}_after_cutoff"
    return when


def _duration(start: datetime | str, stop: datetime | str) -> int | str:
    if isinstance(start, str):
        return start
    if isinstance(stop, str):
        return stop
    if stop < start:
        return "timestamps_reversed"
    return (stop - start) // MS


def _phases(row: ReceiptTiming, as_of: datetime) -> dict[str, int | str]:
    status = op_status.normalize(row.status) if isinstance(row.status, str) else ""
    if status not in op_status.IN_FLIGHT | op_status.TERMINAL:
        return dict.fromkeys(PHASE_NOTES, "status_unrecognized") | _DISTINCT_GAPS
    created = _edge("enqueue", row.created_at, as_of)
    scheduled = _edge("schedule", row.scheduled_for, as_of)
    started = _edge("claim", row.started_at, as_of)
    # Reject temporally impossible claim intervals, independently of whether
    # a terminal timestamp can establish a valid enqueue-to-terminal span.
    if isinstance(created, datetime):
        if isinstance(started, datetime) and started < created:
            started = "timestamps_reversed"
        if isinstance(scheduled, datetime) and scheduled < created:
            scheduled = "schedule_precedes_enqueue"
    finish_edge = (
        _edge("cancellation" if status == op_status.CANCELLED else "terminal",
              row.finished_at, as_of)
        if status in op_status.TERMINAL else "operation_not_terminal"
    )
    # A recorded end marker cannot corroborate a claim that comes after it.
    # Keep the independent enqueue-to-end measurement where it is ordered.
    if isinstance(started, datetime) and isinstance(finish_edge, datetime) and started > finish_edge:
        started = "timestamps_reversed"
    enqueue_to_cancel_receipt = cancel_marker_to_receipt = "operation_not_cancelled"
    if status == op_status.CANCELLED:
        # finished_at is the cancellation marker. Don't reuse it as the receipt
        # timestamp or mix cancellations into the non-cancelled terminal cohort.
        terminal_gap = "cancellation_closure_not_recorded"
        claim_to_terminal = enqueue_to_terminal = terminal_gap
        enqueue_to_cancellation = _duration(created, finish_edge)
        if isinstance(enqueue_to_cancellation, str):
            enqueue_to_cancel_receipt = cancel_marker_to_receipt = enqueue_to_cancellation
        else:
            receipt = _edge("cancel_receipt", row.cancel_receipt_confirmed_at, as_of)
            cancel_marker_to_receipt = _duration(finish_edge, receipt)
            enqueue_to_cancel_receipt = (
                cancel_marker_to_receipt if isinstance(cancel_marker_to_receipt, str)
                else _duration(created, receipt)
            )
    else:
        enqueue_to_terminal = _duration(created, finish_edge)
        claim_to_terminal = _duration(started, finish_edge)
        enqueue_to_cancellation = "operation_not_cancelled"
    return {
        "enqueue_to_claim": _duration(created, started),
        "recorded_schedule_to_claim": _duration(scheduled, started),
        "claim_to_terminal": claim_to_terminal,
        "enqueue_to_terminal": enqueue_to_terminal,
        "enqueue_to_recorded_cancellation": enqueue_to_cancellation,
        "enqueue_to_cancel_receipt": enqueue_to_cancel_receipt,
        "cancel_marker_to_receipt": cancel_marker_to_receipt,
        **_DISTINCT_GAPS,
    }


def build_inventory(
    rows: Iterable[ReceiptTiming], *, as_of: datetime,
    registered_types: Collection[str] | None = None, limit: int = MAX_SAMPLE,
) -> TimingInventory:
    """Aggregate a bounded caller-ordered sample; p50/p95 use nearest rank.

    No sample is represented by 0 observations and null timings. Unknown raw
    kinds are counted, never echoed. This is not a fleet-wide sample unless
    the caller supplied one, and cutoff checks times rather than reconstructing
    historical status. Timings describe the sampled rows, not unsampled ones.
    """
    cutoff = _utc(as_of)
    if cutoff is None:
        raise ValueError("timezone-aware cutoff required")
    if type(limit) is not int or not 1 <= limit <= MAX_SAMPLE:
        raise ValueError("invalid inventory sample size")
    if registered_types is None:
        from services.operation_bus import OP_REGISTRY

        registered_types = OP_REGISTRY.keys()
    kinds = sorted(set(registered_types))
    summaries = {kind: {phase: _Phase() for phase in PHASE_NOTES} for kind in kinds}
    counts: Counter[str] = Counter()
    inspected = unregistered = 0
    truncated = False

    for i, row in enumerate(islice(rows, limit + 1)):
        if i == limit:
            truncated = True
            break
        inspected += 1
        if not isinstance(row, ReceiptTiming) or not isinstance(row.op_type, str) or row.op_type not in summaries:
            unregistered += 1
            continue
        counts[row.op_type] += 1
        for phase, value in _phases(row, cutoff).items():
            summaries[row.op_type][phase].add(value)

    return TimingInventory(
        tuple(TypeSummary(kind, counts[kind], {
            phase: bucket.freeze() for phase, bucket in summaries[kind].items()
        }) for kind in kinds),
        inspected,
        unregistered,
        truncated,
        cutoff,
        dict(PHASE_NOTES),
    )
