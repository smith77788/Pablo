"""Предпросмотр называет давление на флот и советует, когда оно высокое.

ТЗ 27.05, раздел 11 «Operation forecasting: pressure level» и «Recommendations:
slow down / retry later». Расчёт тот же, что на экране «Инфраструктура»
(infra_pressure), но только чтением: предпросмотр ничего не пишет, в том числе
кэш давления. Ниже «Умеренной» строки нет, сбой — нет строки.
"""
from __future__ import annotations

import asyncio

from services import infra_pressure, op_preview


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


def _fake(score, comps=None, error=None):
    async def f(pool, owner_id, *, cache=True):
        f.cache = cache
        emoji, label = infra_pressure.pressure_level(score)
        d = {"score": score, "level_emoji": emoji, "level_label": label,
             "breakdown": {"components": comps or {}}}
        if error:
            d["error"] = error
        return d
    return f


def test_high_pressure_is_named_with_its_main_cause_and_read_only(monkeypatch):
    fake = _fake(68, {"cooldown": 90, "queue": 40, "flood": 10})
    monkeypatch.setattr(infra_pressure, "compute_pressure", fake)
    p = _run(op_preview._pressure(None, 7))
    assert p["line"] == "Давление на флот: высокая (68 из 100), главное: много аккаунтов на остывании"
    assert fake.cache is False
    assert any("под высокой нагрузкой" in a for a in op_preview._advice(None, None, 10, p))


def test_moderate_pressure_gets_a_line_but_no_advice(monkeypatch):
    monkeypatch.setattr(infra_pressure, "compute_pressure", _fake(40, {"queue": 60}))
    p = _run(op_preview._pressure(None, 7))
    assert p["line"].startswith("Давление на флот: умеренная (40 из 100)")
    assert op_preview._advice(None, None, 10, p) == []


def test_low_pressure_or_failure_adds_nothing(monkeypatch):
    monkeypatch.setattr(infra_pressure, "compute_pressure", _fake(12))
    assert _run(op_preview._pressure(None, 7)) is None
    monkeypatch.setattr(infra_pressure, "compute_pressure", _fake(90, error="db down"))
    assert _run(op_preview._pressure(None, 7)) is None

    async def boom(pool, owner_id, *, cache=True):
        raise RuntimeError("x")
    monkeypatch.setattr(infra_pressure, "compute_pressure", boom)
    assert _run(op_preview._pressure(None, 7)) is None


def test_the_pressure_read_does_not_write_the_cache():
    calls = []

    class Pool:
        async def fetch(self, sql, *a):
            return []

        async def execute(self, *a):
            calls.append(a)

    _run(infra_pressure.compute_pressure(Pool(), 7, cache=False))
    assert calls == []
