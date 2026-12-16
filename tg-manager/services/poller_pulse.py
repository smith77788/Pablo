"""Пульс цикла исполнителя в памяти процесса (ROADMAP R2, шаг 2).

Процесс с ролью `worker` никого не обслуживает по HTTP, и его `/health/ready`
должен отвечать на другой вопрос, чем у веба: «этот процесс разбирает
очередь?». База и цикл событий могут быть в порядке, а цикл `op_worker`
мёртв (упал и ждёт перезапуска в присмотре, завис на одном запросе) — тогда
платформа считает сервис живым, а операции стоят.

Признак жизни в базе (`operation_bus.mark_poller_alive`) общий на весь флот и
не говорит, жив ли ИМЕННО этот процесс. Здесь — время последнего круга этого
процесса, только в памяти: проверка готовности не ходит за ним в базу.

Отсрочка на старте: проверку готовности деплоя платформа делает одну на все
сервисы из репозитория, и строгое «круга ещё не было» уронило бы деплой
исполнителя, пока он поднимает пул и арендует очередь.
"""
from __future__ import annotations

import time

_born = time.monotonic()
_last_round: float | None = None


def beat(now: float | None = None) -> None:
    """Отметить круг цикла исполнителя (в начале каждого круга)."""
    global _last_round
    _last_round = time.monotonic() if now is None else now


def snapshot(now: float | None = None, *, silence_s: float | None = None,
             grace_s: float | None = None) -> dict:
    """Жив ли цикл исполнителя этого процесса.

    `silence_s` — сколько круг может не наступать (по умолчанию тот же порог,
    что у общего признака жизни поллера, `POLLER_SILENCE_S`). `grace_s` —
    сколько процесс может жить без первого круга (по умолчанию тот же порог).
    """
    if silence_s is None or grace_s is None:
        from services.operation_bus import POLLER_SILENCE_S

        silence_s = POLLER_SILENCE_S if silence_s is None else silence_s
        grace_s = POLLER_SILENCE_S if grace_s is None else grace_s
    now = time.monotonic() if now is None else now
    if _last_round is None:
        up = now - _born
        return {"ok": up < grace_s, "starting": True,
                "last_round_ago_sec": None}
    ago = now - _last_round
    return {"ok": ago < silence_s, "starting": False,
            "last_round_ago_sec": round(ago, 1)}


def _reset_for_tests(born: float | None = None) -> None:
    """Сбросить пульс (только для тестов)."""
    global _born, _last_round
    _born = time.monotonic() if born is None else born
    _last_round = None
