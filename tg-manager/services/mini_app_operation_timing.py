"""Signed-owner aggregate launch-to-terminal timing API candidate.

The main KPI is per persisted operation receipt, not time from a client tap
or a guarantee that a Telegram-side result was observed. This route reads
a bounded metadata sample and never returns an operation/owner/target ID.
"""
from __future__ import annotations

import logging
import re
from collections import Counter, defaultdict
from datetime import UTC, datetime, timedelta

from aiohttp import web

from services import op_status
from services.operation_bus import OP_REGISTRY
from services.operation_owner_timing import (
    DEFAULT_SAMPLE, MAX_SAMPLE, MAX_WINDOW, MIN_RANK_OBSERVATIONS,
    _QUEUE_EXCLUSIONS, _read_owner_sample, _size,
)
from services.operation_timing_inventory import ReceiptTiming, build_inventory

PATH = "/api/miniapp/operation_timing"
_UTC_ISO = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?Z")
log = logging.getLogger(__name__)

DEFINITIONS = {
    "launch": "Operation receipt creation in our queue, not the client tap or request transit.",
    "terminal": "Persisted terminal receipt timestamp; not time until the result is read by the owner. "
                "Cancellation uses separate receipt metrics.",
    "recorded_cancellation_elapsed": "Creation to recorded cancellation. It can precede a worker stopping "
                                     "or saving a final result; it is not elapsed time to either.",
    "cancel_receipt_elapsed": "Creation to database timestamp set when the cancellation receipt was written. "
                              "Older or unavailable evidence is not inferred. This is not Telegram stop time.",
    "cancel_marker_to_receipt": "Recorded cancellation to write of its cancellation receipt; not exact commit latency.",
    "success": "Only done receipts are successful. Partial, failed and cancelled are separate outcomes.",
    "enqueue_to_claim": "Creation to recorded claim. Can include intentional scheduling, pauses, approval or retries.",
    "queue_proxy": "Subset with no recorded schedule, approval, pause or known/ambiguous retry. "
                   "Historical readiness may be missing or overwritten; not exact ready-to-claim latency.",
    "recorded_schedule_to_claim": "Current recorded schedule to recorded claim; not original eligibility.",
    "claim_to_terminal": "Recorded claim to persisted terminal outcome; not exclusive worker runtime. "
                         "Claim timestamps may have been overwritten by a retry or recovery.",
    "telegram": "Telegram-specific timing is not recorded by this receipt.",
    "sample": "Most recent receipts by creation in the requested half-open window. "
              "If truncated, use a narrower window. Cohorts show current state at observation.",
}


def _iso(value: datetime) -> str:
    return value.isoformat().replace("+00:00", "Z")


def _time(raw: str | None) -> datetime:
    if not isinstance(raw, str) or not _UTC_ISO.fullmatch(raw):
        raise ValueError("UTC timestamp required")
    return datetime.fromisoformat(raw.replace("Z", "+00:00"))


def _params(query, as_of: datetime) -> tuple[datetime, datetime, int]:
    keys = set(query)
    if any(len(query.getall(key)) != 1 for key in keys):
        raise ValueError("repeated query fields")
    selection = keys - {"limit"}
    if selection == {"days"} and query["days"] in ("1", "7", "30"):
        # Compute the same bounded interval despite an incorrect device clock.
        end = as_of
        start = end - timedelta(days=int(query["days"]))
    elif selection == {"start", "end"}:
        start, end = _time(query["start"]), _time(query["end"])
    else:
        raise ValueError("invalid query fields")
    if not start < end <= as_of or end - start > MAX_WINDOW:
        raise ValueError("invalid window")
    raw_limit = query.get("limit", str(DEFAULT_SAMPLE))
    if not re.fullmatch(r"[1-9][0-9]{0,3}", raw_limit):
        raise ValueError("invalid sample limit")
    limit = int(raw_limit)
    if limit > MAX_SAMPLE:
        raise ValueError("invalid sample limit")
    return start, end, limit


def _compact(phase) -> dict:
    return {
        "observed": phase.observed,
        "unobserved": phase.unobserved,
        "p50_ms": phase.p50_ms,
        "p95_ms": phase.p95_ms,
        "unobserved_reasons": phase.reasons,
    }


def _body(sample) -> dict:
    buckets = defaultdict(list)
    candidates = defaultdict(list)
    exclusions = defaultdict(Counter)
    status_counts: Counter[str] = Counter()
    unknown_kind = 0
    for raw in sample.rows[:sample.limit]:
        receipt = ReceiptTiming.from_metadata(raw)
        status = op_status.normalize(receipt.status)
        if status not in op_status.IN_FLIGHT | op_status.TERMINAL:
            status = "unrecognized"
        status_counts[status] += 1
        if receipt.op_type not in OP_REGISTRY:
            unknown_kind += 1
            continue
        key = (receipt.op_type, _size(raw["total_items"]), status)
        buckets[key].append(receipt)
        marker = raw["queue_scope"]
        if marker == "candidate":
            candidates[key].append(receipt)
        else:
            reason = marker if marker in _QUEUE_EXCLUSIONS else "queue_metadata_ambiguous"
            exclusions[key][reason] += 1

    cohorts = []
    rank_rows = []
    candidates_by_type = defaultdict(list)
    for (kind, size, status), rows in sorted(buckets.items()):
        cohort = build_inventory(rows, as_of=sample.as_of, registered_types=(kind,)).operation_types[0]
        phases = cohort.phases
        acceptable = candidates.get((kind, size, status), [])
        proxy = build_inventory(
            acceptable, as_of=sample.as_of, registered_types=(kind,),
        ).operation_types[0].phases["enqueue_to_claim"]
        candidates_by_type[kind].extend(acceptable)
        terminal = _compact(phases["enqueue_to_terminal"])
        cohorts.append({
            "type": kind, "size": size, "status": status, "count": cohort.samples,
            "terminal_elapsed": terminal,
            "successful_elapsed": terminal if status == op_status.DONE else None,
            "recorded_cancellation_elapsed": (
                _compact(phases["enqueue_to_recorded_cancellation"]) if status == op_status.CANCELLED else None
            ),
            "cancel_receipt_elapsed": (
                _compact(phases["enqueue_to_cancel_receipt"]) if status == op_status.CANCELLED else None
            ),
            "cancel_marker_to_receipt": (
                _compact(phases["cancel_marker_to_receipt"]) if status == op_status.CANCELLED else None
            ),
            "enqueue_to_claim": _compact(phases["enqueue_to_claim"]),
            "recorded_schedule_to_claim": _compact(phases["recorded_schedule_to_claim"]),
            "claim_to_terminal": _compact(phases["claim_to_terminal"]),
            "queue_proxy": _compact(proxy),
            "queue_proxy_excluded": cohort.samples - len(acceptable),
            "queue_exclusions": dict(sorted(exclusions[kind, size, status].items())),
        })
    for kind, rows in candidates_by_type.items():
        metric = build_inventory(
            rows, as_of=sample.as_of, registered_types=(kind,),
        ).operation_types[0].phases["enqueue_to_claim"]
        if metric.observed >= MIN_RANK_OBSERVATIONS:
            rank_rows.append({"type": kind, **_compact(metric)})
    rank_rows.sort(key=lambda item: (-(item["p95_ms"] or 0), item["type"]))

    return {
        "ok": True, "version": 1,
        "sample": {
            "window_start": _iso(sample.start), "window_end": _iso(sample.end),
            "preceding_window_end": _iso(sample.start), "observed_at": _iso(sample.as_of),
            "limit": sample.limit, "count": min(len(sample.rows), sample.limit),
            "truncated": len(sample.rows) > sample.limit, "unknown_type_count": unknown_kind,
        },
        "registry_type_count": len(OP_REGISTRY),
        "sampled_registered_type_count": len({kind for kind, _, _ in buckets}),
        "status_counts": dict(sorted(status_counts.items())),
        "cohorts": cohorts,
        "queue_rank_min_observed": MIN_RANK_OBSERVATIONS,
        "queue_rank": rank_rows,
        "definitions": DEFINITIONS,
    }


def setup_routes(app: web.Application, pool) -> None:
    def reply(data, status=200):
        return web.json_response(data, status=status, headers={"Cache-Control": "no-store"})

    async def get(request: web.Request) -> web.Response:
        from services.mini_app_api import _get_uid

        auth = request.headers.getall("Authorization", [])
        if len(auth) != 1 or not auth[0].startswith("Bearer ") or not auth[0][7:].strip():
            return reply({"ok": False, "error": "unauthorized"}, 401)
        owner = _get_uid(request)
        if type(owner) is not int or not 0 < owner < 2**63:
            return reply({"ok": False, "error": "unauthorized"}, 401)
        observed = datetime.now(UTC)
        try:
            if request.can_read_body:
                raise ValueError("GET has no body")
            start, end, limit = _params(request.query, observed)
        except (TypeError, ValueError, OverflowError):
            return reply({"ok": False, "error": "invalid_window_query"}, 400)
        try:
            sample = await _read_owner_sample(
                pool, owner_id=owner, authenticated_actor_id=owner, window_start=start,
                window_end=end, as_of=observed, limit=limit,
            )
            if sample is None:
                return reply({"ok": False, "error": "unauthorized"}, 401)
            return reply(_body(sample))
        except Exception as exc:
            log.warning("operation timing unavailable (%s)", type(exc).__name__)
            return reply({"ok": False, "error": "timing_unavailable"}, 503)

    # Путь — ЛИТЕРАЛОМ в одной строке, и это не вкусовщина: сторожа слоя
    # (слепок маршрутов, «у ручки нет двери», «ручку никто не зовёт»)
    # читают исходник регуляркой `add_get("…"`. С константой `PATH`
    # ручка была невидима всем трём сразу: она не попала даже в слепок
    # маршрутов, то есть её появление прошло вообще без сторожа.
    app.router.add_get("/api/miniapp/operation_timing", get, allow_head=False)
