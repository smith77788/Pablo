"""Best-effort, same-process hint for freshly committed private Factory work.

The durable queue and its periodic scan remain authoritative. A hint is never
authorization, a Telegram call, or permission to advance a scheduled job.
"""
from __future__ import annotations

import asyncio

from services.factory_roster import PRIVATE_ROSTER_VERSION_KEY

_FIELDS = frozenset({
    "account_ids", "title", "about", "channel_count", "name_mode",
    "username_template", "first_post", "pin_first_post", "seed_count", "engage_count", "is_group",
    "prefix", "count", "username_pattern", "acc_id", PRIVATE_ROSTER_VERSION_KEY,
})
_INACTIVE = ("username_template", "username_pattern", "first_post",
             "pin_first_post", "seed_count", "engage_count")


class FactoryWake:
    def __init__(self, pool):
        self.pool = pool
        self.ready = asyncio.Event()
        self.ids: set[int] = set()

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
