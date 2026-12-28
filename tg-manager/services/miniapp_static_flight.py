"""Share active computations for identical immutable Mini App asset versions."""
from __future__ import annotations

import asyncio

# Сколько сборок (минификация + gzip) идут в потоках одновременно. Сборка — чистый
# Python и держит GIL. Первое открытие после выкладки тянет разом ~80 скриптов, и
# раньше каждый уходил в свой поток пула (до 32 сразу): цикл событий получал GIL
# в очереди среди десятков потоков. В проде 27.12.2026 в 18:19 это 80 ответов по
# 3–5,4 с и остановка цикла на 2,1–3,4 с — вместе с ботом и операциями. Работа
# та же (CPU один), но два потока оставляют циклу заметную долю GIL. Два, а не
# один: зависшее чтение одного файла не должно держать все остальные.
MAX_PARALLEL = 2


class StaticFlight:
    """App-local rendezvous; result storage still belongs to the caller's cache."""

    def __init__(self, max_parallel: int = MAX_PARALLEL) -> None:
        self._running: dict[tuple, asyncio.Task] = {}
        self._slots = asyncio.Semaphore(max(1, int(max_parallel)))

    async def run(self, key: tuple, compute, *args, publish=None):
        task = self._running.get(key)
        if task is None:
            async def build():
                async with self._slots:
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
