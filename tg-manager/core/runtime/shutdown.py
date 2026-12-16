"""Штатная остановка процесса по SIGTERM/SIGINT без KeyboardInterrupt.

ПОЧЕМУ НЕ `signal.signal(SIGTERM, raise KeyboardInterrupt)`. Так было в
main.py, и это выглядело рабочим: процесс завершался, `finally` в main()
выполнялся. Но исключение из обработчика сигнала вылетает в ПРОИЗВОЛЬНОЙ
точке байткода главного потока, выходит из цикла событий, и `asyncio.run`
при закрытии отменяет ВСЕ задачи разом — до того, как `finally` в main()
получает управление. Проверено экспериментом на 3.12: к первой строке
`finally` задача-операция уже отменена. Значит окно `op_worker.shutdown`
«дать операциям доработать до grace_s» не работало никогда: каждый деплой
обрывал шаг посреди действия в Telegram, а иногда сама операция получала
KeyboardInterrupt вместо отмены.

Здесь сигнал обрабатывает цикл событий (`loop.add_signal_handler`), и всё,
что он делает, — отменяет ОДНУ главную задачу. Остальные задачи живут, пока
уборка в `finally` сама не решит, кого ждать и кого отменять. Повторный
сигнал уборку не обрывает: платформа всё равно добьёт процесс SIGKILL по
своему таймауту, а прерванная на середине уборка хуже доработанной.
"""
from __future__ import annotations

import asyncio
import logging
import signal
from collections.abc import Awaitable, Callable

log = logging.getLogger(__name__)

STOP_SIGNALS: tuple[signal.Signals, ...] = (signal.SIGTERM, signal.SIGINT)


class _StopState:
    __slots__ = ("received",)

    def __init__(self) -> None:
        self.received: signal.Signals | None = None


async def run_until_stopped(main: Callable[[], Awaitable[object]]) -> bool:
    """Выполнить main(); сигнал остановки отменяет только её задачу.

    Возвращает True, если main() завершилась из-за сигнала (штатная
    остановка), False — если сама. Исключения main() пробрасываются.
    """
    loop = asyncio.get_running_loop()
    task = asyncio.ensure_future(main())
    state = _StopState()

    def _on_signal(sig: signal.Signals) -> None:
        if state.received is not None:
            log.warning("Повторный сигнал %s: остановка уже идёт, дожидаемся уборки", sig.name)
            return
        state.received = sig
        log.info("Получен %s — штатная остановка: новые операции не берём, текущие сворачиваем",
                 sig.name)
        task.cancel()

    installed: list[signal.Signals] = []
    for sig in STOP_SIGNALS:
        try:
            loop.add_signal_handler(sig, _on_signal, sig)
            installed.append(sig)
        except (NotImplementedError, RuntimeError, ValueError):
            log.debug("Сигнал %s нельзя повесить на цикл событий", sig.name)
    try:
        await task
    except asyncio.CancelledError:
        if state.received is None:
            raise
        return True
    finally:
        for sig in installed:
            loop.remove_signal_handler(sig)
    return state.received is not None


def run(main: Callable[[], Awaitable[object]]) -> bool:
    """Точка входа процесса: `asyncio.run` с кооперативной остановкой."""
    return asyncio.run(run_until_stopped(main))
