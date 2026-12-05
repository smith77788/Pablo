"""PostgreSQL reservation protocol for an explicitly approved channel canary.

No route, worker or Bot API write is enabled by this module. The caller must
validate fresh owner/plan scope and the approved before-state before claiming.
The rehearsal schema deliberately lives outside the production migrations.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID, uuid4

from services.channel_description_probe import _channel_dialog_id


@dataclass(frozen=True)
class ApprovedCanary:
    owner_id: int
    request_id: UUID
    plan_id: UUID
    channel_id: int
    bot_id: int
    revision: int
    before: str
    desired: str

    def identity(self) -> tuple[int, bytes]:
        canonical = _channel_dialog_id(self.channel_id)
        if (canonical is None or not isinstance(self.request_id, UUID) or not isinstance(self.plan_id, UUID)
                or any(type(i) is not int or not 0 < i < 2**63
                       for i in (self.owner_id, self.bot_id, self.revision))):
            raise ValueError("invalid approved identity")
        for value in (self.before, self.desired):
            if not isinstance(value, str) or len(value) > 255 or "\x00" in value:
                raise ValueError("invalid description")
        binding = json.dumps([str(self.plan_id), canonical, self.bot_id, self.revision,
                              self.before, self.desired], ensure_ascii=False, separators=(",", ":"))
        return canonical, hashlib.sha256(binding.encode("utf-8")).digest()


@dataclass(frozen=True)
class Claim:
    state: str
    executor_key: UUID | None = None


@dataclass(frozen=True)
class Observed:
    channel_id: int
    bot_id: int
    revision: int
    right_confirmed: bool
    description: str
    read_started_at: datetime


async def _read(pool, plan: ApprovedCanary, binding: bytes) -> str:
    row = await pool.fetchrow(
        """SELECT state,binding FROM channel_canary_attempts
           WHERE owner_id=$1 AND request_id=$2""", plan.owner_id, plan.request_id,
    )
    if not row:
        return "not_found"
    return row["state"] if bytes(row["binding"]) == binding else "binding_conflict"


async def lookup(pool, plan: ApprovedCanary) -> str:
    _, binding = plan.identity()
    return await _read(pool, plan, binding)


async def reserve(pool, plan: ApprovedCanary) -> Claim:
    """Commit a single executor key before sending. Replays never get it."""
    canonical, binding = plan.identity()
    attempt = uuid4()
    row = await pool.fetchval(
        """INSERT INTO channel_canary_attempts(owner_id,request_id,plan_id,dialog_id,binding,attempt,state)
           VALUES($1,$2,$3,$4,$5,$6,'dispatching')
           ON CONFLICT DO NOTHING RETURNING attempt""",
        plan.owner_id, plan.request_id, plan.plan_id, canonical, binding, attempt,
    )
    if row is not None:
        return Claim("dispatching", row)
    state = await _read(pool, plan, binding)
    return Claim("not_admitted" if state == "not_found" else state)


async def finish_request(pool, plan: ApprovedCanary, executor_key: UUID, *, acknowledged: bool) -> str:
    """Only the process that received the key can attest to a returned ACK."""
    _, binding = plan.identity()
    if not isinstance(executor_key, UUID) or type(acknowledged) is not bool:
        raise ValueError("invalid executor outcome")
    result = await pool.fetchval(
        """UPDATE channel_canary_attempts SET state=$5,updated_at=clock_timestamp()
           WHERE owner_id=$1 AND request_id=$2 AND binding=$3 AND attempt=$4 AND state='dispatching'
           RETURNING state""", plan.owner_id, plan.request_id, binding, executor_key,
        "awaiting_read" if acknowledged else "unknown",
    )
    return result or "not_accepted"


async def record_readback(pool, plan: ApprovedCanary, evidence: Observed) -> str:
    """Independent matched reads release the hold only after a known ACK."""
    canonical, binding = plan.identity()
    same_scope = (_channel_dialog_id(evidence.channel_id) == canonical
                  and type(evidence.bot_id) is int and evidence.bot_id == plan.bot_id
                  and type(evidence.revision) is int and evidence.revision == plan.revision
                  and evidence.right_confirmed is True and isinstance(evidence.description, str)
                  and isinstance(evidence.read_started_at, datetime)
                  and evidence.read_started_at.utcoffset() is not None)
    if not same_scope:
        return await _read(pool, plan, binding)
    matched = evidence.description == plan.desired
    if matched:
        row = await pool.fetchval(
            """UPDATE channel_canary_attempts SET
                 state=CASE WHEN state='awaiting_read' THEN 'verified' ELSE 'match_held' END,
                 updated_at=clock_timestamp()
               WHERE owner_id=$1 AND request_id=$2 AND binding=$3 AND state IN ('awaiting_read','unknown')
                 AND updated_at <= $4 AND $4 <= clock_timestamp()
               RETURNING state""", plan.owner_id, plan.request_id, binding, evidence.read_started_at,
        )
    else:
        row = await pool.fetchval(
            """UPDATE channel_canary_attempts SET state='unknown',updated_at=clock_timestamp()
               WHERE owner_id=$1 AND request_id=$2 AND binding=$3 AND state='match_held'
                 AND updated_at <= $4 AND $4 <= clock_timestamp()
               RETURNING state""", plan.owner_id, plan.request_id, binding, evidence.read_started_at,
        )
    return row or await _read(pool, plan, binding)
