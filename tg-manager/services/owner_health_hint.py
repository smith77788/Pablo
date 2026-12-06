"""Process-local wake for a committed, quick check of one's own accounts.

No delivery guarantee: the durable queue and ordinary poll remain primary.
A mailbox exists only while the combined non-sharded worker is idle.
"""
from __future__ import annotations

import asyncio
from contextlib import contextmanager


class _Mailbox:
    def __init__(self, pool) -> None:
        self.pool = pool
        self.loop = asyncio.get_running_loop()
        self.ready = asyncio.Event()
        self.ids: set[int] = set()
        self.accepting = True

    async def take(self, timeout: float) -> list[int]:
        try:
            await asyncio.wait_for(self.ready.wait(), timeout)
        except TimeoutError:
            return []
        finally:
            self.accepting = False
        return list(self.ids)


_mailboxes: dict[int, _Mailbox] = {}


@contextmanager
def listen(pool):
    box = _Mailbox(pool)
    key = id(pool)
    if key in _mailboxes:
        # If two loops share one pool, leave the original listener alone.
        yield None
        return
    _mailboxes[key] = box
    try:
        yield box
    finally:
        del _mailboxes[key]


def offer(op_id: int, *, pool) -> None:
    """Publish a best-effort wake without a database or network call."""
    if type(op_id) is not int or not 0 < op_id < 2**63:
        return
    box = _mailboxes.get(id(pool))
    if box is None or box.pool is not pool or not box.accepting or len(box.ids) >= 32:
        return
    try:
        if asyncio.get_running_loop() is not box.loop:
            return
    except RuntimeError:
        return
    box.ids.add(op_id)
    box.ready.set()
