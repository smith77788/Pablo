"""Best-effort, same-process hints for confirmed private Factory work.

The durable queue and its periodic scan remain authoritative. A hint is never
authorization, a Telegram call, or permission to advance a scheduled job.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime
from time import monotonic

from services.factory_roster import PRIVATE_ROSTER_VERSION_KEY

_FIELDS = frozenset({
    "account_ids", "title", "about", "channel_count", "name_mode",
    "username_template", "first_post", "pin_first_post", "seed_count", "engage_count", "is_group",
    "prefix", "count", "username_pattern", "acc_id", PRIVATE_ROSTER_VERSION_KEY,
})
_INACTIVE = ("username_template", "username_pattern", "first_post",
             "pin_first_post", "seed_count", "engage_count")


QUEUE_WAIT_REASON = "Часть выбранных аккаунтов занята. Ждём весь подтверждённый набор, цели сохранены."


@dataclass
class _LeaseWait:
    owner_id: int
    scheduled_for: datetime
    missing: set[int]
    expires: float


class FactoryWake:
    def __init__(self, pool):
        self.pool = pool
        self.ready = asyncio.Event()
        self.ids: set[int] = set()
        self.waits: dict[int, _LeaseWait] = {}

    def hint(self, op_id: int) -> None:
        if len(self.ids) < 32:
            self.ids.add(op_id)
            self.ready.set()

    async def take(self, timeout: float) -> list[int]:
        try:
            await asyncio.wait_for(self.ready.wait(), timeout)
        except TimeoutError:
            return []
        ids = list(self.ids)
        self.ids.clear()
        self.ready.clear()
        return ids


    def watch(self, op_id: int, owner_id: int, scheduled_for: datetime, missing: set[int]) -> None:
        self._expire()
        if missing and (op_id in self.waits or len(self.waits) < 32):
            self.waits[op_id] = _LeaseWait(owner_id, scheduled_for, set(missing), monotonic() + 90)

    def _expire(self) -> None:
        now = monotonic()
        for op, row in list(self.waits.items()):
            if row.expires <= now:
                del self.waits[op]

    def released(self, ids: list[int]) -> None:
        self._expire()
        for row in self.waits.values():
            row.missing.difference_update(ids)

    async def advance_ready_waits(self) -> None:
        self._expire()
        ready = [(op, row) for op, row in self.waits.items() if not row.missing]
        if not ready:
            return  # no scan or DB traffic on idle polls or partial releases
        for op, _ in ready:
            del self.waits[op]
        # Compare the deadline issued by this exact automated wait. A user's
        # changed schedule, pause, cancel, approval or a live lease always wins.
        # The regular scanner remains the only path to actually run the job.
        await self.pool.execute(
            """WITH eligible AS (
                SELECT q.id FROM operation_queue q
                 JOIN UNNEST($1::bigint[], $2::bigint[], $3::timestamptz[]) r(id,owner_id,deadline)
                   ON q.id=r.id AND q.owner_id=r.owner_id AND q.scheduled_for=r.deadline
                WHERE q.scheduled_for>now() AND q.status='pending'
                  AND q.op_type='bulk_create_channels' AND q.last_error=$4
                  AND q.params -> $5::text = 'true'::jsonb
                  AND q.pause_requested IS NOT TRUE AND q.requires_approval IS NOT TRUE
                  AND NOT (q.params ?| ARRAY['stopped_account_ids','strict_usernames','ordered_name_plan'])
                  AND COALESCE(q.params->>'username_template','')=''
                  AND COALESCE(q.params->>'first_post','')=''
                  AND COALESCE(q.params->>'pin_first_post','false')='false'
                  AND COALESCE(q.params->>'seed_count','0')='0'
                  AND COALESCE(q.params->>'engage_count','0')='0'
                  AND NOT EXISTS (
                       SELECT 1 FROM jsonb_array_elements_text(q.params->'account_ids') AS selected(id)
                       LEFT JOIN tg_accounts a ON a.id=selected.id::bigint AND a.owner_id=q.owner_id
                       WHERE a.id IS NULL OR a.is_active IS NOT TRUE OR a.session_str IS NULL
                          OR a.op_lease_until>=now() OR a.cooldown_until>=now()
                  )
                FOR UPDATE OF q SKIP LOCKED
            )
            UPDATE operation_queue q SET scheduled_for=now()
              FROM eligible e WHERE q.id=e.id""",
            [op for op, _ in ready], [row.owner_id for _, row in ready],
            [row.scheduled_for for _, row in ready], QUEUE_WAIT_REASON, PRIVATE_ROSTER_VERSION_KEY,
            timeout=1.0,
        )


_current: FactoryWake | None = None


def listen(pool) -> FactoryWake:
    global _current
    _current = FactoryWake(pool)
    return _current


def offer(pool, op_type, params, op_id, size) -> None:
    current = _current
    if (not current or current.pool is not pool or op_type != "bulk_create_channels"
            or not 1 <= size <= 50 or params.keys() - _FIELDS
            or any(params.get(field) for field in _INACTIVE)):
        return
    current.hint(op_id)


def lease_wake(pool) -> FactoryWake | None:
    wake = _current
    return wake if wake and wake.pool is pool else None


def note_lease_release(pool, ids: list[int]) -> None:
    wake = lease_wake(pool)
    if wake and wake.waits:
        wake.released(ids)
