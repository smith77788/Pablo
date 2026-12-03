"""Синтетическая нагрузка только на локальный HTTP; без Telegram и боевой БД."""
from __future__ import annotations

import asyncio

import pytest
from aiohttp import TCPConnector
from aiohttp.test_utils import TestClient, TestServer

from services import payment_webhook


class FakePool:
    def __init__(self):
        self.calls = self.active = self.peak = 0
        self.entered = asyncio.Event()
        self.release = asyncio.Event()
        self.fails = False

    async def fetchval(self, sql):
        assert sql == "SELECT 1"
        self.calls += 1
        self.active += 1
        self.peak = max(self.peak, self.active)
        self.entered.set()
        try:
            await self.release.wait()
            if self.fails:
                raise ConnectionRefusedError("private-db")
            return 1
        finally:
            self.active -= 1


def make_test_app(pool):
    # Ставим production-регистрацию health routes без подключения Telegram и
    # тяжелых API-модулей. Остальные маршруты не нужны этой проверке.
    from types import ModuleType
    import sys
    import services

    with pytest.MonkeyPatch.context() as patch:
        for name, function in (
            ("email_oauth", "add_routes"), ("rest_api", "add_routes"),
            ("mini_app_api", "setup_routes"), ("managed_bot_webhooks", "add_routes"),
        ):
            stub = ModuleType(f"services.{name}")
            setattr(stub, function, lambda *a, **kw: None)
            patch.setitem(sys.modules, stub.__name__, stub)
            patch.setattr(services, name, stub, raising=False)
        return payment_webhook.make_app(pool, None)


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["ok", "refused", "timeout"])
async def test_http_concurrent_probes_do_not_multiply_db_queries(mode, monkeypatch):
    pool = FakePool()
    pool.fails = mode == "refused"
    if mode == "timeout":
        monkeypatch.setattr(payment_webhook, "READY_DB_TIMEOUT_SEC", 0.2)
    app = make_test_app(pool)
    async with TestClient(TestServer(app), connector=TCPConnector(limit=0)) as client:
        calls = [asyncio.create_task(client.get("/health/ready")) for _ in range(100)]
        await asyncio.wait_for(pool.entered.wait(), 2)
        alive = await client.get("/health")
        assert alive.status == 200
        assert await alive.text() == "OK"
        # Give the outstanding requests a chance to reach the handler.
        await asyncio.sleep(0.05)
        if mode != "timeout":
            pool.release.set()
        responses = await asyncio.wait_for(asyncio.gather(*calls), 5)
        assert {r.status for r in responses} == {200 if mode == "ok" else 503}
        for response in responses:
            assert response.headers["Cache-Control"] == "no-store"
            assert (await response.json())["db"]["ok"] is (mode == "ok")
            assert "private-db" not in await response.text()
        assert (pool.calls, pool.peak) == (1, 1)


@pytest.mark.asyncio
async def test_reset_after_window_reports_outage_then_recovery(monkeypatch):
    monkeypatch.setattr(payment_webhook, "READY_HTTP_REUSE_SEC", 0.05)
    pool = FakePool()
    pool.release.set()
    async with TestClient(TestServer(make_test_app(pool))) as client:
        assert (await client.get("/health/ready")).status == 200
        pool.fails = True
        await asyncio.sleep(0.08)
        assert (await client.get("/health/ready")).status == 503
        pool.fails = False
        await asyncio.sleep(0.08)
        assert (await client.get("/health/ready")).status == 200
    assert pool.calls == 3


@pytest.mark.asyncio
async def test_cancelling_one_waiter_does_not_cancel_the_shared_query():
    pool = FakePool()
    probe = payment_webhook.ReadinessProbe(pool)
    try:
        disconnected = asyncio.create_task(probe.get())
        waiting = asyncio.create_task(probe.get())
        await asyncio.wait_for(pool.entered.wait(), 2)
        disconnected.cancel()
        with pytest.raises(asyncio.CancelledError):
            await disconnected
        pool.release.set()
        assert (await waiting)["ok"]
        assert pool.calls == 1
    finally:
        await probe.close(None)


@pytest.mark.asyncio
async def test_pool_isolation_and_shutdown_cancel_pending_measurement():
    stuck, healthy = FakePool(), FakePool()
    healthy.release.set()
    first = payment_webhook.ReadinessProbe(stuck)
    second = payment_webhook.ReadinessProbe(healthy)
    waiting = asyncio.create_task(first.get())
    try:
        await asyncio.wait_for(stuck.entered.wait(), 2)
        assert (await asyncio.wait_for(second.get(), 2))["ok"]
        await first.close(None)
        with pytest.raises(asyncio.CancelledError):
            await waiting
        assert stuck.active == 0
    finally:
        await first.close(None)
        await second.close(None)
