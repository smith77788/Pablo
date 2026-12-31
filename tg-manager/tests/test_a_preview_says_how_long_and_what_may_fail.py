"""Предпросмотр запуска говорит, сколько займёт и сколько может не выйти.

ТЗ 27.05, разделы 05 и 11: перед запуском — длительность и вероятные сбои.
Прогноз давно считал intelligence_engine.predict_operation, но в
подтверждение запуска он не доходил. Тесты держат: строки прогноза есть в
том же ответе предпросмотра, который мини-апп показывает в «Да / Нет»;
сбой прогноза не ломает предпросмотр; прогноз ничего не пишет.
"""
from __future__ import annotations

import asyncio
import inspect

import pytest

from services import op_preview


class Pool:
    async def fetchrow(self, *a, **k):
        return None

    async def fetch(self, *a, **k):
        return []

    async def fetchval(self, *a, **k):
        return None


def _summary(monkeypatch, predict, items=120):
    from services import intelligence_engine

    monkeypatch.setattr(intelligence_engine, "predict_operation", predict)
    return asyncio.new_event_loop().run_until_complete(
        op_preview.summarize(Pool(), 7, "check_phones", {"account_ids": [1, 2]}, total_items=items))


def _prediction(**kw):
    from services.intelligence_engine import OperationPrediction

    base = dict(op_type="check_phones", item_count=120, account_count=2, estimated_minutes=45,
                estimated_minutes_min=30, estimated_minutes_max=75, success_probability=0.9,
                expected_success_items=108, expected_failed_items=12, confidence="medium")
    base.update(kw)
    return OperationPrediction(**base)


def test_the_confirmation_says_how_long_and_how_many_may_fail(monkeypatch):
    async def predict(pool, owner, op, items, accounts):
        assert (owner, op, items, accounts) == (7, "check_phones", 120, 2)
        return _prediction()

    s = _summary(monkeypatch, predict)
    assert "Займёт: около 30 мин – 1 ч 15 мин (по вашим прошлым запускам)" in s["lines"]
    assert any(line.startswith("Может не выйти: около 12 из 120") for line in s["lines"])
    assert s["forecast"]["minutes"] == 45 and s["forecast"]["expected_failed"] == 12


def test_without_history_the_estimate_says_it_is_rough(monkeypatch):
    async def predict(*a):
        return _prediction(confidence="low", estimated_minutes=0, estimated_minutes_min=0,
                           estimated_minutes_max=0, expected_failed_items=0)

    s = _summary(monkeypatch, predict)
    assert "Займёт: около меньше минуты (грубо, истории запусков мало)" in s["lines"]
    assert not any(line.startswith("Может не выйти") for line in s["lines"])


def test_a_broken_forecast_leaves_the_preview_as_it_was(monkeypatch):
    async def predict(*a):
        raise RuntimeError("boom")

    s = _summary(monkeypatch, predict)
    assert s["forecast"] is None and s["preview"] is True
    assert s["lines"][0].startswith("Действие:")


def test_no_targets_no_forecast(monkeypatch):
    async def predict(*a):
        raise AssertionError("не должен вызываться")

    assert _summary(monkeypatch, predict, items=0)["forecast"] is None


def test_the_forecast_only_reads():
    from services import intelligence_engine

    src = inspect.getsource(op_preview._forecast) + inspect.getsource(intelligence_engine._predict_impl)
    for word in ("execute(", "INSERT", "UPDATE ", "DELETE"):
        assert word not in src, word
