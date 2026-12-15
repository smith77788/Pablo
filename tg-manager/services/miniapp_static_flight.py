"""Share active computations for identical immutable Mini App asset versions."""
from __future__ import annotations

import asyncio


class StaticFlight:
    """App-local rendezvous; result storage still belongs to the caller's cache."""

    def __init__(self) -> None:
        self._running: dict[tuple, asyncio.Task] = {}

    async def run(self, key: tuple, compute, *args, publish=None):
        task = self._running.get(key)
        if task is None:
            async def build():
                value = await asyncio.to_thread(compute, *args)
                if publish is not None:
                    # Publish before removing the rendezvous: an arriving client
                    # must always see either this flight or the cached value.
                    publish(value)
                return value

            task = asyncio.create_task(build())
            self._running[key] = task

            def done(completed: asyncio.Task) -> None:
                if self._running.get(key) is completed:
                    self._running.pop(key, None)
                # Every HTTP client may have disconnected; still reap the error.
                if not completed.cancelled():
                    completed.exception()

            task.add_done_callback(done)
        return await asyncio.shield(task)
