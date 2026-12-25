"""Готовность процесса-исполнителя: жив ли его цикл, а не только база (ROADMAP R2).

Без Telegram и боевой БД: база — заглушка, пульс цикла — в памяти процесса.
"""
from __future__ import annotations

import inspect
import time

import pytest

from services import op_worker, payment_webhook, poller_pulse

# Часы monotonic на Linux идут с загрузки машины: на свежем раннере ноль — это ещё не «давно».
LONG_AGO = time.monotonic() - 10**6


class OkPool:
    async def fetchval(self, sql):
        assert sql == "SELECT 1"
        return 1


@pytest.fixture(autouse=True)
def _fresh_pulse():
    poller_pulse._reset_for_tests()
    yield
    poller_pulse._reset_for_tests()


def test_before_first_round_ready_only_within_grace():
    poller_pulse._reset_for_tests(born=1000.0)
    early = poller_pulse.snapshot(1000.0 + 299, silence_s=300, grace_s=300)
    late = poller_pulse.snapshot(1000.0 + 301, silence_s=300, grace_s=300)
    assert early == {"ok": True, "starting": True, "last_round_ago_sec": None}
    assert late["ok"] is False and late["starting"] is True


def test_round_must_be_recent():
    poller_pulse.beat(now=500.0)
    fresh = poller_pulse.snapshot(500.0 + 10, silence_s=300, grace_s=300)
    stale = poller_pulse.snapshot(500.0 + 301, silence_s=300, grace_s=300)
    assert fresh == {"ok": True, "starting": False, "last_round_ago_sec": 10.0}
    assert stale["ok"] is False and stale["last_round_ago_sec"] == 301.0


def test_default_threshold_is_the_shared_poller_silence():
    from services.operation_bus import POLLER_SILENCE_S

    poller_pulse.beat(now=0.0)
    assert poller_pulse.snapshot(POLLER_SILENCE_S - 1)["ok"] is True
    assert poller_pulse.snapshot(POLLER_SILENCE_S + 1)["ok"] is False


@pytest.mark.asyncio
async def test_worker_with_dead_loop_is_not_ready(monkeypatch):
    poller_pulse.beat(now=LONG_AGO)
    body = await payment_webhook.readiness(OkPool(), role="worker")
    assert body["db"]["ok"] is True
    assert body["poller"]["ok"] is False
    assert body["ok"] is False


@pytest.mark.asyncio
async def test_worker_with_live_loop_is_ready():
    poller_pulse.beat()
    body = await payment_webhook.readiness(OkPool(), role="worker")
    assert body["poller"]["ok"] is True and body["ok"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("role", ["all", "web"])
async def test_web_roles_do_not_depend_on_the_executor_loop(role):
    poller_pulse.beat(now=LONG_AGO)
    body = await payment_webhook.readiness(OkPool(), role=role)
    assert "poller" not in body
    assert body["ok"] is True


@pytest.mark.asyncio
async def test_worker_http_probe_answers_503_when_loop_is_dead():
    from aiohttp.test_utils import TestClient, TestServer

    poller_pulse.beat(now=LONG_AGO)
    app = payment_webhook.make_app(OkPool(), None, role="worker")
    async with TestClient(TestServer(app)) as client:
        resp = await client.get("/health/ready")
        assert resp.status == 503
        assert (await resp.json())["poller"]["ok"] is False
        assert (await client.get("/health")).status == 200


def test_executor_loop_beats_every_round_before_the_lease():
    # Пульс ставится в начале круга, до аренды: процесс без аренды жив и ждёт
    # её, его нельзя считать упавшим.
    src = inspect.getsource(op_worker.run)
    loop = src[src.index("while True:"):]
    beat_at = loop.index("_poller_pulse.beat()")
    assert beat_at < loop.index("acquire_executor_lease")
    assert loop.index("_watchdog_tick += 1") < beat_at
