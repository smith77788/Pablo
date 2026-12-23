"""Одиночный таймаут шага обслуживания — не тревога владельцу.

23.12.2026 в проде шаг `geo_channel_series` (чтение из базы под
`asyncio.wait_for(..., timeout=3)`) один раз не уложился в 3 секунды — база
притормозила на контрольной точке, следующий круг прошёл чисто. Но счётчик
`infragram_maintenance_step_failures_total` вырос, и через час владелец
получил «⚠ Сбой обслуживания воркера: сброс зависших операций, уборка занятых
аккаунтов или оповещения могли не сработать». За неделю такое было 13 раз —
все одиночные таймауты двух шагов с коротким лимитом.

Правило: таймаут идёт в счётчик тревоги только с третьего подряд у того же
шага; успех обнуляет серию; любое другое исключение считается сразу.
"""
import asyncio

import pytest

from services import op_worker

_FAIL = "infragram_maintenance_step_failures_total"


@pytest.fixture
def metrics(monkeypatch):
    seen: list[tuple] = []
    monkeypatch.setattr(op_worker, "_reliability_metric",
                        lambda n, v=1.0, **lbl: seen.append((n, lbl)))
    monkeypatch.setattr(op_worker, "_maintenance_timeouts", {}, raising=False)
    return seen


async def _slow():
    await asyncio.wait_for(asyncio.sleep(1), timeout=0.001)


async def _ok():
    return None


async def _broken():
    raise RuntimeError("ошибка в коде шага")


def _run(*steps):
    async def go():
        for name, step in steps:
            await op_worker._maintenance_step(name, step)
    asyncio.run(go())


def test_a_single_timeout_does_not_count_as_a_watchdog_failure(metrics):
    _run(("geo_channel_series", _slow))
    assert metrics == [], (
        "одиночный таймаут шага посчитан сбоем сторожа — через час владелец "
        f"получит тревогу о сбое, которого не было: {metrics}")


def test_a_success_resets_the_streak(metrics):
    _run(("geo_channel_series", _slow), ("geo_channel_series", _slow),
         ("geo_channel_series", _ok),
         ("geo_channel_series", _slow), ("geo_channel_series", _slow))
    assert metrics == [], (
        "таймауты, разделённые успешным кругом, сложились в тревогу: "
        f"{metrics}")


def test_three_timeouts_in_a_row_still_reach_the_owner(metrics):
    _run(*[("geo_channel_series", _slow)] * 3)
    assert metrics == [(_FAIL, {"where": "geo_channel_series"})], (
        "шаг, который не проходит три круга подряд, замолчал — владелец не "
        f"узнает, что сторож стоит: {metrics}")


def test_streaks_are_counted_per_step(metrics):
    _run(("geo_channel_series", _slow), ("park_stale_health_owner_intent", _slow),
         ("geo_channel_series", _slow), ("park_stale_health_owner_intent", _slow))
    assert metrics == [], f"таймауты разных шагов сложились в одну серию: {metrics}"


def test_any_other_error_still_counts_at_once(metrics):
    _run(("watchdog_stale", _broken))
    assert metrics == [(_FAIL, {"where": "watchdog_stale"})], (
        f"ошибка кода в стороже больше не доходит до владельца: {metrics}")


def test_cancellation_is_still_not_a_step_failure(metrics):
    async def _cancel():
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        _run(("cancel", _cancel))
    assert metrics == []
