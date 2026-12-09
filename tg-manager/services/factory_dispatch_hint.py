"""Best-effort dispatch hints and bounded lease checks for private Factory work.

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
    expires: float


class FactoryWake:
    def __init__(self, pool, *, immediate: bool = True):
        self.pool = pool
        self.immediate = immediate
        self.ready = asyncio.Event()
        self.ids: set[int] = set()
        self.waits: dict[int, _LeaseWait] = {}
        self._restore_attempted = False
        self._overflow_until = 0.0
        self._overflow_after: tuple[datetime, int] | None = None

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
            self.waits[op_id] = _LeaseWait(owner_id, scheduled_for, monotonic() + 90)

    async def remember(self, op_id: int, owner_id: int, deadline: datetime, missing: set[int]) -> None:
        self.watch(op_id, owner_id, deadline, missing)
        if not missing:
            return
        # The normal 90-second requeue has already committed. If this small
        # best-effort write loses the connection, that fallback is unaffected.
        # Trim only a bounded index range; an idle worker performs no cleanup.
        result = await asyncio.wait_for(self.pool.execute(
            """WITH expired AS (
                SELECT op_id FROM private_factory_lease_wait
                WHERE wake_deadline <= now() AND op_id<>$1
                ORDER BY wake_deadline, op_id LIMIT 32 FOR UPDATE SKIP LOCKED
            ), pruned AS (
                DELETE FROM private_factory_lease_wait w USING expired e
                WHERE w.op_id=e.op_id RETURNING w.op_id
            )
            INSERT INTO private_factory_lease_wait(op_id,owner_id,wake_deadline)
            SELECT id,owner_id,scheduled_for FROM operation_queue
             WHERE id=$1 AND owner_id=$2 AND scheduled_for=$3 AND scheduled_for>now()
               AND status='pending' AND op_type='bulk_create_channels' AND last_error=$4
            ON CONFLICT (op_id) DO UPDATE SET wake_deadline=EXCLUDED.wake_deadline
              WHERE private_factory_lease_wait.owner_id=EXCLUDED.owner_id
                AND private_factory_lease_wait.wake_deadline<EXCLUDED.wake_deadline""",
            op_id, owner_id, deadline, QUEUE_WAIT_REASON, timeout=1.0,
        ), timeout=1.0)

        # Persist all exact waits. The per-process memory budget is not a
        # reason to silently discard the only restart checkpoint.
        if op_id not in self.waits and result == "INSERT 0 1":
            now = monotonic()
            if self._overflow_until <= now:
                self._overflow_after = None
            self._overflow_until = now + 90

    async def restore_waits(self) -> None:
        if self._restore_attempted:
            return
        self._restore_attempted = True
        rows = await asyncio.wait_for(self.pool.fetch(
            """WITH recent AS MATERIALIZED (
                SELECT op_id,owner_id,wake_deadline FROM private_factory_lease_wait
                WHERE wake_deadline>now() AND wake_deadline<=now()+interval '90 seconds'
                ORDER BY wake_deadline,op_id LIMIT 33
            )
            SELECT w.op_id,w.owner_id,w.wake_deadline,q.id IS NOT NULL AS restorable FROM recent w
               LEFT JOIN operation_queue q ON q.id=w.op_id AND q.owner_id=w.owner_id
                AND q.scheduled_for=w.wake_deadline
                AND q.status='pending' AND q.op_type='bulk_create_channels'
                AND q.last_error=$1 AND q.params -> $2::text = 'true'::jsonb
                AND q.pause_requested IS NOT TRUE AND q.requires_approval IS NOT TRUE
               ORDER BY w.wake_deadline,w.op_id""",
            QUEUE_WAIT_REASON, PRIVATE_ROSTER_VERSION_KEY, timeout=1.0,
        ), timeout=1.0)
        if len(rows) > 32:
            self._overflow_until = monotonic() + 90
        for row in rows:
            op_id = row['op_id']
            if row['restorable'] and op_id not in self.waits and len(self.waits) < 32:
                self.waits[op_id] = _LeaseWait(row['owner_id'], row['wake_deadline'], monotonic() + 90)

    def _expire(self) -> None:
        now = monotonic()
        for op, row in list(self.waits.items()):
            if row.expires <= now:
                del self.waits[op]

    async def advance_ready_waits(self) -> None:
        self._expire()
        waits = list(self.waits.items())
        overflow = self._overflow_until > monotonic()
        if not waits and not overflow:
            return  # no extra query on idle polls
        # Releases can happen in a different process. Poll only the exact
        # bounded tickets issued here, never the whole queue or account fleet.
        # Compare the deadline issued by this exact automated wait. A user's
        # changed schedule, pause, cancel, approval or a live lease always wins.
        # The regular scanner remains the only path to actually run the job.
        args = (
            [op for op, _ in waits], [row.owner_id for _, row in waits],
            [row.scheduled_for for _, row in waits], QUEUE_WAIT_REASON, PRIVATE_ROSTER_VERSION_KEY,
        )
        # Keyset through at most 128 durable marks per regular poll. In full
        # batches advance at most 32 rows; never grow the in-memory mailbox.
        # Scan happens only in a bounded overflow window. The fast/idle path
        # has no dependency on reading the durable table each poll.
        if overflow:
            cold_window = """
                SELECT op_id AS id,owner_id,wake_deadline AS deadline
                FROM private_factory_lease_wait
                WHERE wake_deadline>now() AND wake_deadline<=now()+interval '90 seconds'
                  AND ($6::timestamptz IS NULL OR (wake_deadline,op_id)>($6,$7::bigint))
                ORDER BY wake_deadline,op_id LIMIT 128
            """
            args += self._overflow_after or (None, 0)
        else:
            cold_window = "SELECT NULL::bigint AS id,NULL::bigint AS owner_id,NULL::timestamptz AS deadline WHERE false"
        moved = await asyncio.wait_for(self.pool.fetch(
            f"""WITH cold_window AS MATERIALIZED ({cold_window}),
            tickets AS (
                SELECT id,owner_id,deadline FROM
                  UNNEST($1::bigint[], $2::bigint[], $3::timestamptz[]) r(id,owner_id,deadline)
                UNION
                SELECT id,owner_id,deadline FROM cold_window
            ), eligible AS (
                SELECT q.id FROM operation_queue q JOIN tickets r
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
                ORDER BY q.scheduled_for,q.id LIMIT 32 FOR UPDATE OF q SKIP LOCKED
            ), advanced AS (
                UPDATE operation_queue q SET scheduled_for=now()
                FROM eligible e WHERE q.id=e.id RETURNING q.id
            )
            SELECT id,NULL::timestamptz AS cursor_due,NULL::bigint AS cursor_id,0::bigint AS page_size FROM advanced
            UNION ALL
            SELECT NULL,last.deadline,last.id,(SELECT count(*) FROM cold_window)
            FROM (SELECT id,deadline FROM cold_window ORDER BY deadline DESC,id DESC LIMIT 1) last""",
            *args, timeout=1.0,
        ), timeout=1.0)
        if overflow:
            cursor = next((r for r in moved if r["id"] is None), None)
            if not cursor and self._overflow_after is None:
                self._overflow_until = 0.0
            self._overflow_after = (
                (cursor["cursor_due"],cursor["cursor_id"]) if cursor and cursor["page_size"] == 128 else None
            )
        # Keep blocked/locked tickets for a later regular poll. Drop only
        # the version we actually moved (a new attempt could replace it).
        observed = dict(waits)
        for row in moved:
            op_id = row["id"]
            if op_id is not None and self.waits.get(op_id) is observed.get(op_id):
                self.waits.pop(op_id, None)


_current: FactoryWake | None = None


def listen(pool, *, immediate: bool = True) -> FactoryWake:
    global _current
    _current = FactoryWake(pool, immediate=immediate)
    return _current


def offer(pool, op_type, params, op_id, size) -> None:
    current = _current
    if (not current or not current.immediate or current.pool is not pool or op_type != "bulk_create_channels"
            or not 1 <= size <= 50 or params.keys() - _FIELDS
            or any(params.get(field) for field in _INACTIVE)):
        return
    current.hint(op_id)


def lease_wake(pool) -> FactoryWake | None:
    wake = _current
    return wake if wake and wake.pool is pool else None
