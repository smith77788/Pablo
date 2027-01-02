from __future__ import annotations

from datetime import datetime, timezone
import pytest

from services.virtual_layer import (
    apply_signal,
    decay,
    effective,
    cascade,
    cascade_from_counts,
    temporal_pattern,
    normalize_rules,
    rank,
    LOST,
    HOT,
    WARM,
    COLD,
)


def test_rank_and_ladder():
    assert rank("new") == 0
    assert rank("ready") == 4
    assert rank("purchased") == 5
    assert rank(LOST) == -1
    assert rank("unknown") == -1


def test_apply_signal_basic():
    now = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)
    
    # С нуля в curious через opened
    res = apply_signal(None, "opened", confidence=0.7, now=now)
    assert res is not None
    assert res["value"] == "curious"
    assert res["confidence"] == 0.7
    assert res["reason"] == "signal:opened"
    assert res["expires_at"] is not None

    # Негативный сигнал ведет в lost
    res_neg = apply_signal({"value": "interested", "confidence": 0.8}, "blocked", now=now)
    assert res_neg is not None
    assert res_neg["value"] == LOST
    assert res_neg["expires_at"] is None

    # Слабый сигнал не опускает
    res_weak = apply_signal({"value": "ready", "confidence": 0.9}, "opened", now=now)
    assert res_weak is None


def test_decay_logic():
    now = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)
    # Просроченный curious
    past_exp = datetime(2026, 5, 30, 12, 0, tzinfo=timezone.utc)
    state = {"value": "curious", "confidence": 0.6, "expires_at": past_exp}
    
    res = decay(state, now=now)
    assert res is not None
    assert res["value"] == "new"
    assert res["value_changed"] is True

    # Терминальный не распадается
    term = {"value": "purchased", "confidence": 1.0, "expires_at": None}
    assert decay(term, now=now) is None


def test_cascade_and_counts():
    # Достаточно горячих
    child_values = ["ready", "ready", "qualified", "curious", "new"]
    c = cascade(child_values, hot_at="ready", min_count=2, min_share=0.2)
    assert c == HOT

    # По счетчикам
    counts = {"ready": 10, "qualified": 15, "curious": 5}
    res = cascade_from_counts(counts, hot_at="ready", min_count=5, min_share=0.2)
    assert res == HOT

    # Пусто
    assert cascade_from_counts({}, hot_at="ready") is None


def test_temporal_pattern():
    # climbing
    t_climb = [
        {"from_value": "new", "to_value": "curious"},
        {"from_value": "curious", "to_value": "interested"},
    ]
    assert temporal_pattern(t_climb) == "climbing"

    # bouncing
    t_bounce = [
        {"from_value": "new", "to_value": "ready"},
        {"from_value": "ready", "to_value": "curious"},
        {"from_value": "curious", "to_value": "ready"},
    ]
    assert temporal_pattern(t_bounce) == "bouncing"


def test_normalize_rules():
    raw = {
        "signal_target": {"opened": "interested"},
        "ttl_hours": {"curious": 50},
        "audience": {"min_count": 10}
    }
    r = normalize_rules(raw)
    assert r["signal_target"]["opened"] == "interested"
    assert r["ttl_hours"]["curious"] == 50
    assert r["audience"]["min_count"] == 10
