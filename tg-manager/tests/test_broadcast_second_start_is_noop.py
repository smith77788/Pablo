"""Вторая задача на ту же рассылку не запускается (прод-разбор 02.01.2027).

После рестарта рассылку поднимают двое: `broadcaster.resume_interrupted` и
исполнитель её операции в очереди (op_worker стартует раньше). `start()`
безусловно подменял задачу в `_running`, и две задачи гнали один список
параллельно: журнал доставки пишется после отправки, так что часть
подписчиков получала сообщение дважды. Плюс завершение старой задачи стирало
запись новой, и `is_running` врал «не идёт».
"""
from __future__ import annotations

import asyncio

from services import broadcaster


def test_second_start_of_a_running_broadcast_does_nothing(monkeypatch):
    runs: list[int] = []
    gate = asyncio.Event()

    async def fake_run(pool, session, broadcast_id, *a, **k):
        runs.append(broadcast_id)
        await gate.wait()

    monkeypatch.setattr(broadcaster, "run", fake_run)

    async def scenario():
        assert broadcaster.start(None, None, 901, "t", 1, "x") is True
        first = broadcaster._running[901]
        assert broadcaster.start(None, None, 901, "t", 1, "x") is False
        assert broadcaster._running[901] is first
        await asyncio.sleep(0)
        assert runs == [901], "одна задача на рассылку"
        gate.set()
        await first
        await asyncio.sleep(0)
        assert not broadcaster.is_running(901)
        # Закончилась — снова можно запустить.
        gate.clear()
        assert broadcaster.start(None, None, 901, "t", 1, "x") is True
        gate.set()
        second = broadcaster._running.get(901)
        if second is not None:
            await second

    asyncio.new_event_loop().run_until_complete(scenario())


def test_old_task_finishing_does_not_erase_the_live_one():
    async def scenario():
        async def quick():
            return None
        old = asyncio.create_task(quick())
        live = asyncio.create_task(asyncio.sleep(10))
        broadcaster._running[902] = live
        await old
        broadcaster._on_broadcast_done(902, old)
        assert broadcaster._running.get(902) is live
        live.cancel()
        try:
            await live
        except asyncio.CancelledError:
            pass
        broadcaster._running.pop(902, None)

    asyncio.new_event_loop().run_until_complete(scenario())
