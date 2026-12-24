from datetime import datetime, timedelta, timezone
from services.virtual_layer import (
    decay,
    effective,
    rank,
    ttl_for,
    LADDER,
    LOST,
)


def test_rank_and_terminal():
    assert rank("new") == 0
    assert rank("ready") == 4
    assert rank("purchased") == 5
    assert rank(LOST) == -1
    assert rank("unknown") == -1


def test_decay_not_expired():
    now = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)
    future = now + timedelta(hours=10)
    state = {"value": "ready", "confidence": 0.9, "expires_at": future}
    assert decay(state, now=now) is None


def test_decay_terminal_states():
    now = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)
    past = now - timedelta(hours=10)
    for term in ["purchased", LOST]:
        state = {"value": term, "confidence": 0.9, "expires_at": past}
        assert decay(state, now=now) is None


def test_decay_single_step():
    now = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)
    # ready TTL is 24 hours
    past = now - timedelta(hours=2)
    state = {"value": "ready", "confidence": 0.8, "expires_at": past}
    res = decay(state, now=now)
    assert res is not None
    assert res["value"] == "qualified"
    assert res["value_changed"] is True
    assert res["confidence"] < 0.8


def test_decay_reaches_bottom():
    now = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)
    # Long ago, should drop to bottom ('new') and clear expires_at
    past = now - timedelta(days=30)
    state = {"value": "ready", "confidence": 0.9, "expires_at": past}
    res = decay(state, now=now)
    assert res is not None
    assert res["value"] == "new"
    assert res["expires_at"] is None
    assert res["value_changed"] is True


def test_effective_state():
    now = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)
    past = now - timedelta(hours=2)
    state = {"value": "ready", "confidence": 0.8, "expires_at": past}
    eff = effective(state, now=now)
    assert eff["value"] == "qualified"
