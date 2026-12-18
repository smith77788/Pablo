"""Короткий сбой SQL-подготовки не отключает парковку проверки здоровья."""
import asyncio

import pytest

from services import op_worker as worker


class ParkingPool:
    def __init__(self, failures):
        self.failures = list(failures)
        self.calls = []

    async def execute(self, query, *args):
        self.calls.append((query, args))
        if self.failures:
            raise self.failures.pop(0)
        return "UPDATE 1"


@pytest.mark.asyncio
async def test_one_sql_timeout_is_repaired_before_reporting_failure(monkeypatch):
    pool = ParkingPool([TimeoutError()])
    metrics = []
    monkeypatch.setattr(worker, "_reliability_metric", lambda *a, **kw: metrics.append((a, kw)))
    await worker._park_stale_health_owner_intent(pool, "claimed_by=$1", "stopped-test-worker")
    assert len(pool.calls) == 2
    assert pool.calls[0] == pool.calls[1]
    assert "FOR UPDATE SKIP LOCKED" in pool.calls[0][0]
    assert metrics == []


@pytest.mark.asyncio
async def test_persistent_timeout_remains_visible_and_bounded(monkeypatch, caplog):
    pool = ParkingPool([TimeoutError(), TimeoutError(), TimeoutError()])
    metrics = []
    monkeypatch.setattr(worker, "_reliability_metric", lambda *a, **kw: metrics.append((a, kw)))
    await worker._park_stale_health_owner_intent(pool, "TRUE")
    assert len(pool.calls) == 2
    assert metrics == [(("infragram_maintenance_step_failures_total",),
                        {"where": "park_stale_health_owner_intent"})]
    assert any("park_stale_health_owner_intent упал (TimeoutError)" in r.getMessage()
               for r in caplog.records)


@pytest.mark.asyncio
async def test_sql_programming_error_is_not_retried(monkeypatch):
    pool = ParkingPool([ValueError("synthetic SQL error")])
    metrics = []
    monkeypatch.setattr(worker, "_reliability_metric", lambda *a, **kw: metrics.append((a, kw)))
    await worker._park_stale_health_owner_intent(pool, "TRUE")
    assert len(pool.calls) == 1
    assert len(metrics) == 1


@pytest.mark.asyncio
async def test_shutdown_cancellation_does_not_retry_or_raise_alarm(monkeypatch):
    pool = ParkingPool([asyncio.CancelledError()])
    metrics = []
    monkeypatch.setattr(worker, "_reliability_metric", lambda *a, **kw: metrics.append((a, kw)))
    with pytest.raises(asyncio.CancelledError):
        await worker._park_stale_health_owner_intent(pool, "TRUE")
    assert len(pool.calls) == 1
    assert metrics == []


@pytest.mark.asyncio
async def test_elapsed_timeout_cancels_first_query_before_retry(monkeypatch):
    from services import health_owner_intent as repair

    monkeypatch.setattr(repair, "_ATTEMPT_TIMEOUT_S", 0.01)
    cancelled = []

    class SlowFirstPool(ParkingPool):
        async def execute(self, query, *args):
            self.calls.append((query, args))
            if len(self.calls) == 1:
                try:
                    await asyncio.sleep(10)
                except asyncio.CancelledError:
                    cancelled.append(True)
                    raise
            return "UPDATE 1"

    pool = SlowFirstPool([])
    metrics = []
    monkeypatch.setattr(worker, "_reliability_metric", lambda *a, **kw: metrics.append((a, kw)))
    await worker._park_stale_health_owner_intent(pool, "TRUE")
    assert cancelled == [True]
    assert len(pool.calls) == 2
    assert metrics == []
